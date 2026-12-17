"""Arranque: lee la configuración y conecta los adaptadores.

En local, desde la raíz del repo:
    BACKEND=memory .venv/bin/python -m services.identity.main

OJO: todavía no se leen eventos (ver consumer.py). Hasta entonces, una baja o un cambio de correo en
Perfiles no cambia el login.
"""
from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from datetime import timedelta

import uvicorn
from fastapi import FastAPI

from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.adapters.memory_repository import InMemoryAccountRepository
from services.identity.api import create_app
from services.identity.domain.service import IdentityService
from urbanmove_shared.adapters.factory import build_clock, build_publisher
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando las cuentas en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": "identity", **env})
    configure_logging(settings)
    if settings.backend != "memory":
        raise NotImplementedError("Identidad aún no tiene adaptadores de AWS (DynamoDB y SSM)")
    clock = build_clock(settings)
    tokens = JwtTokenService(
        # Sin JWT_SIGNING_KEY se genera una: basta para Identidad sola, pero los demás servicios
        # solo aceptarán sus tokens si todos arrancan con la misma.
        key=env_str(env, "JWT_SIGNING_KEY", secrets.token_hex(32)),
        clock=clock,
        access_ttl=timedelta(seconds=env_int(env, "ACCESS_TOKEN_TTL_SECONDS", 15 * 60)),
        refresh_ttl=timedelta(seconds=env_int(env, "REFRESH_TOKEN_TTL_SECONDS", 7 * 24 * 3600)),
    )
    accounts = InMemoryAccountRepository(build_publisher(settings))
    return create_app(IdentityService(accounts, tokens, clock, pseudonym_key=secrets.token_hex(32)), tokens)


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
