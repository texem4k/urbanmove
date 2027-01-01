"""Arranque: lee la configuración y conecta los adaptadores.

En local, desde la raíz del repo:
    BACKEND=memory .venv/bin/python -m services.identity.main

OJO: con BACKEND=memory los eventos no pasan de un servicio a otro. Cada proceso tiene su bus, y
dentro de uno solo el bus es una única cola, no una suscripción por servicio. El recorrido completo
lo prueba services/profiles/tests/test_with_identity.py, que entrega los eventos a mano.
"""
from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from datetime import timedelta

import uvicorn
from fastapi import FastAPI

from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.adapters.table_repository import TableAccountRepository
from services.identity.api import create_app
from services.identity.consumer import handler
from services.identity.domain.service import IdentityService
from urbanmove_shared.adapters.factory import build_clock, build_consumer, build_transactional_table
from urbanmove_shared.config import ConfigError, Settings, env_int, env_secret, env_str
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import configure_logging, get_logger

SERVICE = "identity"  # también la cola (<RESOURCE_PREFIX>identity) y la tabla (<RESOURCE_PREFIX>identity)
logger = get_logger(__name__)


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando las cuentas en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": SERVICE, **env})
    configure_logging(settings)
    # Toda la configuración se valida antes de crear ningún adaptador: así falla al momento.
    jwt_key, pseudonym_key, service_key = (_secreto(env, nombre, settings)
                                           for nombre in ("JWT_SIGNING_KEY", "PSEUDONYM_KEY", "SERVICE_TOKEN_KEY"))
    clock = build_clock(settings)
    try:
        tokens = JwtTokenService(
            key=jwt_key,
            clock=clock,
            access_ttl=timedelta(seconds=env_int(env, "ACCESS_TOKEN_TTL_SECONDS", 15 * 60)),
            refresh_ttl=timedelta(seconds=env_int(env, "REFRESH_TOKEN_TTL_SECONDS", 7 * 24 * 3600)),
            service_key=service_key,
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    accounts = TableAccountRepository(build_transactional_table(settings, f"{settings.resource_prefix}{SERVICE}"))
    service = IdentityService(accounts, tokens, clock, pseudonym_key=pseudonym_key)
    worker = ConsumerWorker(build_consumer(settings, SERVICE), handler(service), nombre=f"{SERVICE}-events")
    return create_app(service, tokens, worker)


def _secreto(env: Mapping[str, str], nombre: str, settings: Settings) -> str:
    """Con AWS es obligatorio. En memoria, si falta, se genera uno: los datos también se pierden al parar.

    OJO: PSEUDONYM_KEY no puede cambiar nunca cuando ya hay cuentas guardadas. Con otra clave
    nadie podría entrar y los seudónimos dejarían de corresponder a sus usuarios.
    """
    valor = env_secret(env, nombre, settings.backend)
    if valor is None:
        # Con JWT_SIGNING_KEY aleatoria, los demás servicios no aceptarán los tokens de esta Identidad,
        # y con SERVICE_TOKEN_KEY aleatoria, Perfiles no podrá reservar correos.
        logger.warning("secreto generado al azar para este arranque", extra={"variable": nombre})
        valor = secrets.token_hex(32)
    return valor


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
