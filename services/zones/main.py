"""Arranque de Zonas: lee la configuración, conecta los adaptadores y lanza la API.

En local (PowerShell, desde `urbanmove/`); después, abrir http://localhost:8001/docs:

    $env:PYTHONPATH = "services\\zones;shared"; $env:BACKEND = "memory"; $env:PORT = "8001"; .\\.venv\\Scripts\\python.exe services\\zones\\main.py
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging

from adapters.memory import InMemoryParkingOccupancy, InMemoryZoneRepository
from api import create_app


def load_settings(env: Mapping[str, str]) -> Settings:
    # BACKEND es obligatorio: si se olvidara en AWS, el servicio parecería sano guardando en memoria.
    env_str(env, "BACKEND")
    return Settings.from_env({"SERVICE_NAME": "zones", **env})


def build_app(settings: Settings) -> FastAPI:
    if settings.backend != "memory":
        raise NotImplementedError("Zonas aún no tiene el adaptador de DynamoDB")
    # TODO ocupación: adaptador HTTP a GET /availability/zones/{id}/parking (la ruta sin /parking
    #   cuenta como demanda). Hasta entonces la ocupación está vacía y siempre se puede bajar la
    #   capacidad.
    return create_app(InMemoryZoneRepository(), InMemoryParkingOccupancy())


def main() -> None:
    settings = load_settings(os.environ)
    configure_logging(settings)
    uvicorn.run(
        build_app(settings),
        host=env_str(os.environ, "HOST", "127.0.0.1"),
        port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON
        timeout_graceful_shutdown=20,  # ECS mata el contenedor 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador, para no reutilizar conexiones cerradas
    )


if __name__ == "__main__":
    main()
