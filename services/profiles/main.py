"""Arranque: lee la configuración y conecta los adaptadores.

En local necesita BACKEND=memory, PORT=8001, IDENTITY_URL=http://localhost:8000 y la misma
JWT_SIGNING_KEY con la que arranca Identidad. Desde la raíz del repo:
    .venv/bin/python -m services.profiles.main

OJO: todavía no se leen eventos (ver consumer.py). Hasta entonces, el perfil no existe hasta el
primer PUT, y una baja o un cambio de correo aquí no cambia el login.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI

from services.profiles.adapters.http_identity import HttpLoginEmail, identity_client
from services.profiles.adapters.jwt_verifier import JwtTokenVerifier
from services.profiles.adapters.memory_repository import InMemoryProfileRepository
from services.profiles.adapters.service_token import ServiceTokenSigner
from services.profiles.api import create_app
from services.profiles.domain.service import ProfileService
from urbanmove_shared.adapters.factory import build_clock, build_publisher
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando los perfiles en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": "profiles", **env})
    configure_logging(settings)
    if settings.backend != "memory":
        raise NotImplementedError("Perfiles aún no tiene adaptadores de AWS (DynamoDB y SSM)")
    clock = build_clock(settings)
    jwt_key = env_str(env, "JWT_SIGNING_KEY")
    profiles = InMemoryProfileRepository(build_publisher(settings))
    # OJO: en el despliegue, la infraestructura debe definir IDENTITY_URL o Perfiles no arranca.
    login_email = HttpLoginEmail(identity_client(env_str(env, "IDENTITY_URL")), ServiceTokenSigner(jwt_key, clock))
    return create_app(ProfileService(profiles, login_email, clock), JwtTokenVerifier(jwt_key, clock))


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
