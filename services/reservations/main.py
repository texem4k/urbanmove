"""Arranque: lee la configuración y conecta los adaptadores.

En local necesita BACKEND=memory, AVAILABILITY_URL (Disponibilidad arrancada), la misma JWT_SIGNING_KEY
con la que arranca Identidad y una EXPIRATION_TOKEN_KEY; PORT es opcional (8000 por defecto, 8002 si se
arranca junto a los demás). En AWS, además, los SNS_TOPIC_ARN_* (para `ReservationRejected`). Desde la raíz:
    .venv/bin/python -m services.reservations.main
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import timedelta

import uvicorn
from fastapi import FastAPI

from services.reservations.adapters.http_availability import HttpVehicleCatalog, availability_client
from services.reservations.adapters.table_repository import TableReservationRepository
from services.reservations.api import create_app
from services.reservations.consumer import handler
from services.reservations.domain.service import ReservationService
from urbanmove_shared.adapters.factory import build_clock, build_consumer, build_publisher, build_transactional_table
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.config import ConfigError, Settings, env_int, env_secret, env_str
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import configure_logging
from urbanmove_shared.service_token import ServiceTokenVerifier

SERVICE = "reservations"  # también la cola (<RESOURCE_PREFIX>reservations) y la tabla (<RESOURCE_PREFIX>reservations)
EXPIRATION_ISSUER = "urbanmove-reservation-expiration"  # contrato con la Lambda L1


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando las reservas en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": SERVICE, **env})
    configure_logging(settings)
    clock = build_clock(settings)
    # La primera es con la que Identidad firma los tokens de usuario; la segunda, solo de Reservas y L1.
    jwt_key = env_secret(env, "JWT_SIGNING_KEY", settings.backend, obligatorio=True)
    expiration_key = env_secret(env, "EXPIRATION_TOKEN_KEY", settings.backend, obligatorio=True)
    if expiration_key == jwt_key:
        raise ConfigError("EXPIRATION_TOKEN_KEY debe ser distinta de JWT_SIGNING_KEY")
    ttl = env_int(env, "RESERVATION_TTL_SECONDS", 60)  # el de la demo (plan §6)
    if ttl <= 0:
        raise ConfigError("RESERVATION_TTL_SECONDS debe ser positivo")
    # OJO: en el despliegue, la infraestructura debe definir AVAILABILITY_URL o Reservas no arranca.
    http = availability_client(env_str(env, "AVAILABILITY_URL"))
    reservations = TableReservationRepository(build_transactional_table(settings, f"{settings.resource_prefix}{SERVICE}"))
    service = ReservationService(reservations, HttpVehicleCatalog(http), build_publisher(settings), clock,
                                 timedelta(seconds=ttl))
    worker = ConsumerWorker(build_consumer(settings, SERVICE), handler(service), nombre=f"{SERVICE}-events")
    return create_app(service, JwtTokenVerifier(jwt_key, clock),
                      ServiceTokenVerifier(expiration_key, EXPIRATION_ISSUER, clock), worker, al_parar=[http.close])


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
