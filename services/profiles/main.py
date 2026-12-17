"""Arranque: lee la configuración y conecta los adaptadores.

En local necesita IDENTITY_URL (p. ej. http://localhost:8000) y la misma JWT_SIGNING_KEY con la
que arranca Identidad. Desde la raíz del repo:
    .venv/bin/python -m uvicorn --factory services.profiles.main:build_app --port 8001 --reload
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import httpx
from fastapi import FastAPI

from services.profiles.adapters.http_identity import TIMEOUT_SEGUNDOS, HttpLoginEmail
from services.profiles.adapters.jwt_verifier import JwtTokenVerifier
from services.profiles.adapters.memory_repository import InMemoryProfileRepository
from services.profiles.api import create_app
from services.profiles.domain.service import ProfileService
from urbanmove_shared.adapters.factory import build_clock, build_publisher
from urbanmove_shared.config import Settings, env_str
from urbanmove_shared.logging import configure_logging


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    settings = Settings.from_env({"SERVICE_NAME": "profiles", **env})
    configure_logging(settings)
    if settings.backend != "memory":
        raise NotImplementedError("Perfiles aún no tiene adaptadores de AWS (DynamoDB y SSM)")
    clock = build_clock(settings)
    profiles = InMemoryProfileRepository(build_publisher(settings))
    # OJO: en el despliegue, la infraestructura debe definir IDENTITY_URL o Perfiles no arranca.
    identity = httpx.Client(base_url=env_str(env, "IDENTITY_URL"), timeout=TIMEOUT_SEGUNDOS)
    service = ProfileService(profiles, HttpLoginEmail(identity), clock)
    return create_app(service, JwtTokenVerifier(env_str(env, "JWT_SIGNING_KEY"), clock))
