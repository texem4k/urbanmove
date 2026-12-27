"""Arranque de Disponibilidad: lee la configuración, conecta los adaptadores y lanza la API y
el consumidor en el mismo proceso.

En local (PowerShell, desde `urbanmove/`); después, abrir http://localhost:8000/docs:

    $env:PYTHONPATH = "services\\availability;shared"; $env:BACKEND = "memory"; .\\.venv\\Scripts\\python.exe services\\availability\\main.py
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from threading import Event, Thread

import uvicorn
from fastapi import FastAPI
from urbanmove_shared.adapters.factory import build_consumer, build_publisher
from urbanmove_shared.config import Settings, env_int, env_str
from urbanmove_shared.logging import configure_logging

import dev
from adapters.memory import InMemoryAvailabilityRepository
from api import create_app
from consumer import AvailabilityConsumer
from use_cases import AvailabilityUseCases

QUEUE = "availability"

# ECS mata el contenedor 30 s después de pedirle que pare: las dos esperas suman menos.
API_SHUTDOWN_SECONDS = 10
CONSUMER_SHUTDOWN_SECONDS = 15


def load_settings(env: Mapping[str, str]) -> Settings:
    # BACKEND es obligatorio: si se olvidara en AWS, el servicio parecería sano guardando en memoria.
    env_str(env, "BACKEND")
    return Settings.from_env({"SERVICE_NAME": "availability", **env})


def build_app(settings: Settings) -> FastAPI:
    if settings.backend != "memory":
        raise NotImplementedError("Disponibilidad aún no tiene el adaptador de DynamoDB")
    repository = InMemoryAvailabilityRepository()
    publisher = build_publisher(settings)
    consumer = AvailabilityConsumer(
        build_consumer(settings, QUEUE), AvailabilityUseCases(repository, publisher)
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = Event()
        # daemon: si el consumidor se quedara colgado, no impediría que el proceso termine.
        thread = Thread(target=consumer.run, args=(stop,), name="consumer", daemon=True)
        thread.start()
        yield  # aquí la API atiende peticiones
        stop.set()
        thread.join(timeout=CONSUMER_SHUTDOWN_SECONDS)

    app = create_app(repository, publisher, lifespan)
    dev.add_routes(app, publisher)  # solo se llega aquí con BACKEND=memory
    dev.publish_sample_data(publisher)
    return app


def main() -> None:
    settings = load_settings(os.environ)
    configure_logging(settings)
    uvicorn.run(
        build_app(settings),
        host=env_str(os.environ, "HOST", "127.0.0.1"),
        port=env_int(os.environ, "PORT", 8000),
        log_config=None,  # la de uvicorn instala sus propios logs, que no son JSON
        timeout_graceful_shutdown=API_SHUTDOWN_SECONDS,
        timeout_keep_alive=75,  # más que los 60 s del balanceador, para no reutilizar conexiones cerradas
    )


if __name__ == "__main__":
    main()
