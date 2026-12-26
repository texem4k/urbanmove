"""Arranque: lee la configuración y conecta los adaptadores.

En local necesita BACKEND=memory, PORT=8002 y la misma JWT_SIGNING_KEY con la que arranca
Identidad. Desde la raíz del repo: python -m services.maintenance.main
AVAILABILITY_URL es la dirección de Disponibilidad. Sin ella, y solo en local, se da por hecho que
todos los vehículos se pueden retirar.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI

from services.maintenance.api import create_app
from services.maintenance.domain.service import MaintenanceService
from services.maintenance.ports import MaintenanceRepository, VehicleStatusReader
from urbanmove_shared.adapters.factory import build_clock, build_dynamodb_client, build_transactional_table
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging, get_logger


def build_repository(settings: Settings) -> MaintenanceRepository:
    table_name = f"{settings.resource_prefix}maintenance"
    if settings.backend == "memory":
        from services.maintenance.adapters.memory.memory_repository import InMemoryMaintenanceRepository
        # Publica cada evento en el bus de la factory al guardarlo, como Streams + `outbox-relay`.
        return InMemoryMaintenanceRepository(build_transactional_table(settings, table_name))
    from services.maintenance.adapters.aws.dynamodb_repository import DynamoMaintenanceRepository
    return DynamoMaintenanceRepository(build_dynamodb_client(settings), table_name)


def build_vehicles(settings: Settings, env: Mapping[str, str]) -> VehicleStatusReader:
    if settings.backend == "memory" and not env.get("AVAILABILITY_URL"):
        from services.maintenance.adapters.memory.memory_vehicles import InMemoryVehicleStatus
        get_logger(__name__).warning("sin AVAILABILITY_URL: no se comprueba el estado de los vehículos")
        return InMemoryVehicleStatus()
    from services.maintenance.adapters.http_availability import HttpVehicleStatus, availability_client
    # OJO: en el despliegue, la infraestructura debe definir AVAILABILITY_URL o Mantenimiento no arranca.
    return HttpVehicleStatus(availability_client(env_str(env, "AVAILABILITY_URL")))


def build_app(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    # Obligatoria aquí, aunque Settings tenga valor por defecto: si se olvidara en un despliegue,
    # el servicio parecería sano guardando las órdenes en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": "maintenance", **env})
    configure_logging(settings)
    clock = build_clock(settings)
    tokens = JwtTokenVerifier(env_str(env, "JWT_SIGNING_KEY"), clock)
    service = MaintenanceService(build_repository(settings), build_vehicles(settings, env), clock)
    return create_app(service, tokens)


def main() -> None:
    uvicorn.run(
        build_app(), host=env_str(os.environ, "HOST", "127.0.0.1"), port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON ni ocultan datos
        timeout_graceful_shutdown=20,  # ECS mata la tarea 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador: si no, reutilizaría conexiones ya cerradas
    )


if __name__ == "__main__":
    main()
