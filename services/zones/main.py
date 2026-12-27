"""Arranque de Zonas: lee la configuración, conecta los adaptadores y lanza la API.

En local (PowerShell, desde `urbanmove/`); después, abrir http://localhost:8001/docs:

    $env:PYTHONPATH = "services\\zones;shared"; $env:BACKEND = "memory"; $env:PORT = "8001"; .\\.venv\\Scripts\\python.exe services\\zones\\main.py

Para bajar la capacidad de una zona, Disponibilidad tiene que estar en marcha en AVAILABILITY_URL
(por defecto http://127.0.0.1:8000). Si no lo está, ese cambio da 503 y lo demás funciona.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging

import dev
from adapters.availability_http import HttpParkingOccupancy
from adapters.memory import InMemoryZoneRepository
from api import create_app

LOCAL_AVAILABILITY_URL = "http://127.0.0.1:8000"


def load_settings(env: Mapping[str, str]) -> Settings:
    # BACKEND es obligatorio: si se olvidara en AWS, el servicio parecería sano guardando en memoria.
    env_str(env, "BACKEND")
    return Settings.from_env({"SERVICE_NAME": "zones", **env})


def build_app(env: Mapping[str, str]) -> FastAPI:
    if load_settings(env).backend != "memory":
        # Al añadirlo: AVAILABILITY_URL sin valor por defecto, para que falle al arrancar si falta.
        raise NotImplementedError("Zonas aún no tiene el adaptador de DynamoDB")
    repository = InMemoryZoneRepository()
    dev.save_sample_zones(repository)
    occupancy = HttpParkingOccupancy(env_str(env, "AVAILABILITY_URL", LOCAL_AVAILABILITY_URL))
    return create_app(repository, occupancy)


def main() -> None:
    configure_logging(load_settings(os.environ))
    uvicorn.run(
        build_app(os.environ),
        host=env_str(os.environ, "HOST", "127.0.0.1"),
        port=env_int(os.environ, "PORT", 8001),  # en local, el 8000 es de Disponibilidad
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON
        timeout_graceful_shutdown=20,  # ECS mata el contenedor 30 s después de pedirle que pare
        timeout_keep_alive=75,  # más que los 60 s del balanceador, para no reutilizar conexiones cerradas
    )


if __name__ == "__main__":
    main()
