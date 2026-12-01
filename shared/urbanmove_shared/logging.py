"""Logging en JSON, una línea por evento, por `stdout`.

CloudWatch recoge `stdout` solo, y Logs Insights sabe consultar JSON. Cada línea
lleva `service`, `environment` y `correlation_id`, así se puede seguir una
petición a través de varios servicios. Además se ocultan los datos sensibles
(password, authorization, token, email) antes de escribir nada.
Solo biblioteca estándar.

OJO: este fichero se llama como el módulo estándar `logging`. Dentro del paquete
no hay problema (`import logging` sigue siendo el estándar), pero nunca ejecutes
este fichero directamente con `python logging.py`.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from urbanmove_shared.config import Settings

# --- 1. Correlation id --------------------------------------------------------
# ContextVar = "variable global" pero propia de cada petición/hilo/tarea asyncio,
# así dos peticiones simultáneas en FastAPI no mezclan sus ids.
_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)


def new_correlation_id() -> str:
    return str(uuid.uuid4())


def set_correlation_id(valor: str | None = None) -> str:
    """Fija el id de la petición actual (o genera uno). Úsalo al entrar una petición o un mensaje SQS."""
    valor = valor or new_correlation_id()
    _correlation_id.set(valor)
    return valor


def get_correlation_id() -> str | None:
    return _correlation_id.get()


# --- 2. Redacción de datos sensibles -----------------------------------------
CLAVES_SENSIBLES = ("password", "authorization", "token", "email", "dni", "nie")
OCULTO = "***"


PROFUNDIDAD_MAX = 10  # evita recursión infinita con diccionarios que se contienen a sí mismos

# Red de seguridad para TEXTO libre (mensajes, excepciones, valores): no sustituye a no
# escribir datos sensibles en los mensajes, solo atrapa los descuidos más típicos.
_PATRON_CLAVE_VALOR = re.compile(
    r"(?i)\b(\w*(?:%s)\w*)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)" % "|".join(CLAVES_SENSIBLES)
)
_PATRON_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+")
_PATRON_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

def scrub_text(texto: str) -> str:
    """Oculta 'password=...', 'Bearer ...' y direcciones de correo dentro de un texto."""
    texto = _PATRON_CLAVE_VALOR.sub(lambda m: f"{m.group(1)}{m.group(2)}{OCULTO}", texto)
    texto = _PATRON_BEARER.sub(lambda m: f"{m.group(1)} {OCULTO}", texto)
    return _PATRON_EMAIL.sub(OCULTO, texto)


def redact(valor: Any, _nivel: int = 0) -> Any:
    """Devuelve una copia con los valores sensibles sustituidos por '***'.

    Una clave es sensible si CONTIENE alguna palabra de la lista, sin importar
    mayúsculas: 'Authorization', 'access_token' o 'user_email' quedan ocultas.
    Recorre diccionarios y listas anidados, y limpia los textos con scrub_text.
    No modifica el original.
    """
    if _nivel > PROFUNDIDAD_MAX:
        return "<profundidad máxima>"
    if isinstance(valor, dict):
        return {
            k: OCULTO if any(s in str(k).lower() for s in CLAVES_SENSIBLES) else redact(v, _nivel + 1)
            for k, v in valor.items()
        }
    if isinstance(valor, (list, tuple, set, frozenset)):
        return [redact(v, _nivel + 1) for v in valor]
    if isinstance(valor, str):
        return scrub_text(valor)
    return valor


def _serializar(objeto: Any) -> str:
    """Qué hacer con lo que json no sabe escribir. Nunca llama a str() de objetos arbitrarios
    (podrían contener secretos): solo fechas y Decimal, el resto se anota por su tipo."""
    if isinstance(objeto, (datetime, date)):
        return objeto.isoformat()
    if isinstance(objeto, Decimal):
        return str(objeto)
    return f"<{type(objeto).__name__}>"


# --- 3. Formateador JSON --------------------------------------------------------
# Atributos que trae todo LogRecord; lo que no esté aquí lo puso el programador con `extra=`.
_ATRIBUTOS_ESTANDAR = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str = "unknown", environment: str = "local") -> None:
        super().__init__()
        self.service = service
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        linea: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "environment": self.environment,
            "correlation_id": get_correlation_id(),
            "logger": record.name,
            "message": scrub_text(record.getMessage()),
        }
        # Campos extra: logger.info("reserva creada", extra={"vehicle_id": "v1"})
        extras = {k: v for k, v in record.__dict__.items() if k not in _ATRIBUTOS_ESTANDAR}
        for clave, valor in redact(extras).items():
            # Un extra nunca pisa los campos base (así nadie puede falsear correlation_id o service).
            linea[f"extra_{clave}" if clave in linea else clave] = valor
        if record.exc_info:
            linea["exception"] = scrub_text(self.formatException(record.exc_info))
        # default=_serializar: si llega algo no serializable (fecha, Decimal de DynamoDB...) no revienta el log
        return json.dumps(linea, ensure_ascii=False, default=_serializar)


# --- 4. Puesta en marcha ----------------------------------------------------------
def configure_logging(settings: Settings) -> None:
    """Llamar una vez al arrancar el servicio o la Lambda."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(settings.service_name, settings.environment))
    raiz = logging.getLogger()
    raiz.handlers = [handler]  # sustituye, así llamarlo dos veces no duplica líneas
    raiz.setLevel(settings.log_level)


def get_logger(nombre: str) -> logging.Logger:
    return logging.getLogger(nombre)
