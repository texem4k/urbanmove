"""Arranque: lee la configuración y conecta los adaptadores.

En local necesita BACKEND=memory, PORT=8001, IDENTITY_URL=http://localhost:8000 y las mismas
JWT_SIGNING_KEY y SERVICE_TOKEN_KEY con las que arranca Identidad. Desde la raíz del repo:
    .venv/bin/python -m services.profiles.main

OJO: con BACKEND=memory los eventos no pasan de un servicio a otro (ver services/identity/main.py):
el perfil no existe hasta el primer PUT. El recorrido completo lo prueba tests/test_with_identity.py.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI

from services.profiles.adapters.http_identity import HttpLoginEmail, identity_client
from services.profiles.adapters.service_token import ServiceTokenSigner
from services.profiles.adapters.table_repository import TableProfileRepository
from services.profiles.api import create_app
from services.profiles.consumer import handler
from services.profiles.domain.service import ProfileService
from urbanmove_shared.adapters.factory import build_clock, build_consumer, build_transactional_table
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.config import ConfigError, Settings, env_int, env_secret, env_str
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import configure_logging

SERVICE = "profiles"  # también la cola (<RESOURCE_PREFIX>profiles) y la tabla (<RESOURCE_PREFIX>profiles)


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando los perfiles en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": SERVICE, **env})
    configure_logging(settings)
    clock = build_clock(settings)
    # Siempre obligatorias: la primera es con la que Identidad firma los tokens, y la segunda, la que
    # Identidad usa para reconocer las llamadas de Perfiles.
    jwt_key = env_secret(env, "JWT_SIGNING_KEY", settings.backend, obligatorio=True)
    service_key = env_secret(env, "SERVICE_TOKEN_KEY", settings.backend, obligatorio=True)
    if service_key == jwt_key:
        raise ConfigError("SERVICE_TOKEN_KEY debe ser distinta de JWT_SIGNING_KEY")
    profiles = TableProfileRepository(build_transactional_table(settings, f"{settings.resource_prefix}{SERVICE}"))
    # OJO: en el despliegue, la infraestructura debe definir IDENTITY_URL o Perfiles no arranca.
    login_email = HttpLoginEmail(identity_client(env_str(env, "IDENTITY_URL")), ServiceTokenSigner(service_key, clock))
    service = ProfileService(profiles, login_email, clock)
    worker = ConsumerWorker(build_consumer(settings, SERVICE), handler(service), nombre=f"{SERVICE}-events")
    return create_app(service, JwtTokenVerifier(jwt_key, clock), worker)


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
