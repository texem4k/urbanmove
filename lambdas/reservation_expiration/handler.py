"""Lambda L1 `reservation-expiration` (plan §6): cada minuto pide a Reservas que caduque las reservas vencidas.

Quien caduca y emite `ReservationExpired` es Reservas; L1 solo le avisa, con un token de servicio de 60 s
firmado con `EXPIRATION_TOKEN_KEY`. Delgada: `expire_due` hace la llamada y `lambda_handler` la configura.

Si la llamada falla, el error se lanza: la Lambda lo registra y cuenta en su métrica `Errors`. No se
reintenta (`maximum_retry_attempts = 0` en la invocación asíncrona de la Lambda, docs/infra_owner_a.md):
la ejecución del minuto siguiente recoge lo pendiente, y Reservas no caduca nada dos veces.

Variables: `BACKEND` (aws en la Lambda), `RESERVATIONS_URL`, `EXPIRATION_TOKEN_KEY` (la misma que Reservas)
y, con aws, `ENVIRONMENT`.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from urbanmove_shared.logging import set_correlation_id
from urbanmove_shared.ports import MetricsSink
from urbanmove_shared.service_token import ISSUER_RESERVATION_EXPIRATION, ServiceTokenSigner

SERVICE = "reservation-expiration"
RUTA = "/reservations/expire-due"
# La de urbanmove_shared.middleware, que no se importa porque arrastraría starlette al zip (lo comprueba un test).
CORRELATION_HEADER = "X-Correlation-ID"
# La Lambda tiene 30 s. httpx aplica cada timeout a una fase (conectar, escribir, cada trozo leído) por
# separado, así que además hay un plazo total, que se comprueba entre trozo y trozo. Lo peor que puede
# tardar es el plazo total más una lectura: 15 + 12 = 27 s. La lectura (esperar la respuesta) tiene que
# ser mayor que lo que Reservas tarda como mucho en caducar (PLAZO_EXPIRACION, 10 s).
TIMEOUTS = httpx.Timeout(connect=3.0, write=3.0, pool=3.0, read=12.0)
PLAZO_TOTAL_SEGUNDOS = 15.0
MAX_BYTES = 1024  # la respuesta es {"expired": n}

log = logging.getLogger("reservation_expiration")


class ExpirationFailed(Exception):
    """Reservas no caducó las reservas: no respondió a tiempo o respondió algo inesperado."""


class _Excedida(Exception):
    """La respuesta pasó del plazo total o del tamaño máximo."""


def expire_due(client: httpx.Client, signer: ServiceTokenSigner, correlation_id: str | None = None,
               reloj: Callable[[], float] = time.monotonic) -> int:
    """Pide a Reservas que caduque las vencidas y devuelve cuántas caducó.

    Los mensajes de error nunca llevan el token ni el cuerpo de la respuesta.
    """
    cabeceras = {"X-Service-Token": signer.sign()}
    if correlation_id:
        cabeceras[CORRELATION_HEADER] = correlation_id  # para cruzar este log con el de Reservas
    limite = reloj() + PLAZO_TOTAL_SEGUNDOS
    try:
        with client.stream("POST", RUTA, headers=cabeceras) as respuesta:
            estado = respuesta.status_code
            cuerpo = _leer(respuesta, limite, reloj) if estado == 200 else b""
    except httpx.HTTPError as exc:  # sin conexión, timeout de una fase...
        raise ExpirationFailed(f"Reservas no respondió ({type(exc).__name__})") from exc
    except _Excedida as exc:
        raise ExpirationFailed(f"la respuesta de Reservas {exc}") from None
    if estado != 200:
        raise ExpirationFailed(f"Reservas respondió {estado}")
    try:
        caducadas = json.loads(cuerpo)["expired"]
    except (ValueError, KeyError, TypeError, RecursionError):  # no es JSON, o no es un objeto con `expired`
        raise ExpirationFailed("la respuesta de Reservas no trae `expired`") from None
    # `type` y no `isinstance`: True también es un int.
    if type(caducadas) is not int or caducadas < 0:
        raise ExpirationFailed("`expired` no es un entero >= 0")
    return caducadas


def _leer(respuesta: httpx.Response, limite: float, reloj: Callable[[], float]) -> bytes:
    trozos, leidos = [], 0
    for trozo in respuesta.iter_bytes():
        leidos += len(trozo)
        if leidos > MAX_BYTES:
            raise _Excedida(f"pasa de {MAX_BYTES} bytes")
        if reloj() > limite:
            raise _Excedida(f"tardó más de {PLAZO_TOTAL_SEGUNDOS:g} s")
        trozos.append(trozo)
    return b"".join(trozos)


def run(client: httpx.Client, signer: ServiceTokenSigner, metrics: MetricsSink,
        correlation_id: str | None = None) -> dict[str, int]:
    correlation_id = set_correlation_id(correlation_id)  # en cada línea de log de esta ejecución
    caducadas = expire_due(client, signer, correlation_id)
    # También cuando es 0: un hueco en la métrica significa que L1 no se ejecutó.
    metrics.emit("ReservationsExpired", caducadas)
    log.info("reservas caducadas", extra={"count": caducadas})
    return {"expired": caducadas}


def build(env: Mapping[str, str]) -> tuple[httpx.Client, ServiceTokenSigner, MetricsSink]:
    """Lee la configuración. Falla con `ConfigError` si falta algo o no es válido."""
    from urbanmove_shared.adapters.factory import build_clock, build_metrics_sink
    from urbanmove_shared.config import ConfigError, Settings, env_secret, env_str
    from urbanmove_shared.logging import configure_logging

    # Obligatoria, aunque Settings tenga valor por defecto: si se olvidara, se aceptaría la clave de
    # ejemplo y las métricas se quedarían en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": SERVICE, **env})
    if settings.backend == "aws":
        # Es una dimensión de la métrica: con el valor por defecto ("local"), la alarma que vigila que
        # llegue la de este entorno saltaría como si L1 no se ejecutara.
        env_str(env, "ENVIRONMENT")
    configure_logging(settings)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # su línea por petición repite la de `run`
    clave = env_secret(env, "EXPIRATION_TOKEN_KEY", settings.backend, obligatorio=True)
    try:
        url = httpx.URL(env_str(env, "RESERVATIONS_URL").strip())
    except httpx.InvalidURL:
        url = None
    # Sin ruta ni parámetros: se les añadiría la ruta de Reservas y la llamada acabaría en un 404.
    if (url is None or url.scheme not in ("http", "https") or not url.host
            or url.path not in ("", "/") or url.query):
        raise ConfigError("RESERVATIONS_URL debe ser http(s)://host[:puerto], sin ruta, p. ej. http://alb.example")
    client = httpx.Client(
        base_url=url, timeout=TIMEOUTS,  # no sigue redirecciones
        # Una llamada por minuto: una conexión guardada entre ejecuciones no ahorra nada, y el balanceador la
        # cierra a los 60 s, justo cuando se volvería a usar.
        limits=httpx.Limits(max_keepalive_connections=0),
    )
    signer = ServiceTokenSigner(clave, ISSUER_RESERVATION_EXPIRATION, build_clock(settings))
    return client, signer, build_metrics_sink(settings)


_DEPENDENCIAS: tuple[httpx.Client, ServiceTokenSigner, MetricsSink] | None = None


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    # Se crean una vez y se reutilizan mientras el entorno de la Lambda siga "caliente". Si la
    # configuración falla, se vuelve a intentar (y a fallar) en cada ejecución: cuenta en `Errors`.
    global _DEPENDENCIAS
    if _DEPENDENCIAS is None:
        _DEPENDENCIAS = build(os.environ)
    return run(*_DEPENDENCIAS, correlation_id=getattr(context, "aws_request_id", None))
