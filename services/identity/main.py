"""Arranque: lee la configuración y conecta los adaptadores.

En local, desde la raíz del repo:
    .venv/bin/python -m uvicorn --factory services.identity.main:build_app --reload
"""
from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from datetime import timedelta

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
    return create_app(IdentityService(accounts, tokens, clock, pseudonym_key=secrets.token_hex(32)))
