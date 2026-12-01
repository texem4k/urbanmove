"""El envelope: el sobre común de todos los eventos (plan §5).

Todo evento viaja como JSON con estos campos: event_id, event_type, timestamp,
source, schema_version, correlation_id y data. Aquí se crean y se validan.
Solo biblioteca estándar. El contenido de `data` de cada tipo de evento se valida
después, con los esquemas de shared/event_schemas/; aquí solo se exige que sea un objeto JSON.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from urbanmove_shared.logging import get_correlation_id, new_correlation_id

VERSION_ACTUAL = "1.0"
VERSION_MAYOR_SOPORTADA = 1
_FORMATO_FECHA = "%Y-%m-%dT%H:%M:%SZ"  # UTC, segundos, como en el plan: 2026-11-20T13:30:00Z
_PATRON_VERSION = re.compile(r"^(\d+)\.(\d+)$")
_PATRON_TIPO = re.compile(r"^[A-Z][A-Za-z0-9]*$")  # PascalCase: RideFinished


class EnvelopeError(ValueError):
    """El evento recibido no es válido. Un consumidor lo manda a la DLQ en vez de romperse.

    Los mensajes nombran el campo, nunca su valor: los eventos pueden llevar datos personales.
    """


def _texto(datos: dict, campo: str) -> str:
    valor = datos.get(campo)
    if not isinstance(valor, str) or not valor.strip():
        raise EnvelopeError(f"'{campo}' falta o no es un texto no vacío")
    return valor


def _uuid(datos: dict, campo: str) -> str:
    valor = _texto(datos, campo)
    try:
        canonico = str(uuid.UUID(valor)) == valor.lower()
    except ValueError:
        canonico = False
    if not canonico:
        raise EnvelopeError(f"'{campo}' no es un UUID válido")
    return valor


@dataclass(frozen=True)
class Envelope:
    event_id: str
    event_type: str
    timestamp: str
    source: str
    schema_version: str
    correlation_id: str
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        try:
            return json.dumps(self.to_dict(), ensure_ascii=False)
        except TypeError:
            raise EnvelopeError("'data' contiene valores que no son JSON") from None

    @classmethod
    def from_dict(cls, datos: Any) -> "Envelope":
        """Lector TOLERANTE: valida lo que conoce e ignora los campos que no conoce,
        así añadir un campo a un evento no rompe a los consumidores antiguos."""
        if not isinstance(datos, dict):
            raise EnvelopeError("el evento debe ser un objeto JSON")
        event_type = _texto(datos, "event_type")
        if not _PATRON_TIPO.match(event_type):
            raise EnvelopeError("'event_type' debe estar en PascalCase")
        timestamp = _texto(datos, "timestamp")
        try:
            datetime.strptime(timestamp, _FORMATO_FECHA)
        except ValueError:
            raise EnvelopeError("'timestamp' debe ser ISO 8601 UTC, p. ej. 2026-11-20T13:30:00Z") from None
        version = _texto(datos, "schema_version")
        coincidencia = _PATRON_VERSION.match(version)
        if not coincidencia:
            raise EnvelopeError("'schema_version' debe tener la forma 'mayor.menor'")
        if int(coincidencia.group(1)) != VERSION_MAYOR_SOPORTADA:
            raise EnvelopeError("'schema_version' con versión mayor no soportada")
        if not isinstance(datos.get("data"), dict):
            raise EnvelopeError("'data' debe ser un objeto JSON")
        return cls(
            event_id=_uuid(datos, "event_id"),
            event_type=event_type,
            timestamp=timestamp,
            source=_texto(datos, "source"),
            schema_version=version,
            correlation_id=_uuid(datos, "correlation_id"),
            data=datos["data"],
        )

    @classmethod
    def from_json(cls, texto: str | bytes) -> "Envelope":
        try:
            return cls.from_dict(json.loads(texto))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise EnvelopeError("el evento no es JSON válido") from None


def new_event(
    event_type: str,
    source: str,
    data: dict[str, Any],
    correlation_id: str | None = None,
    ahora: datetime | None = None,
) -> Envelope:
    """Crea un evento nuevo, ya validado. `ahora` solo existe para poder fijar la hora en tests."""
    ahora = ahora or datetime.now(timezone.utc)
    envelope = Envelope(
        event_id=str(uuid.uuid4()),
        event_type=event_type,
        timestamp=ahora.astimezone(timezone.utc).strftime(_FORMATO_FECHA),
        source=source,
        schema_version=VERSION_ACTUAL,
        # Si hay una petición en curso se hereda su id; si no, empieza un flujo nuevo.
        correlation_id=correlation_id or get_correlation_id() or new_correlation_id(),
        data=data,
    )
    return Envelope.from_dict(envelope.to_dict())  # lo que producimos pasa la misma validación que lo que leemos
