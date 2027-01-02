"""Lambda `maintenance-detector` (L2, plan §6): punto de entrada. La lógica está en `detector.py`.

Lee la configuración y conecta las dependencias. L2 se identifica ante Mantenimiento con un token de servicio de
60 s firmado con `DETECTOR_TOKEN_KEY`, uno por llamada.

Variables: `BACKEND` (aws en la Lambda), `MAINTENANCE_URL`, `DETECTOR_TOKEN_KEY` (la misma que Mantenimiento) y, con
aws, `ENVIRONMENT`.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from detector import Maintenance, detect
from maintenance_client import HttpMaintenance
from urbanmove_shared.adapters.factory import build_clock, build_metrics_sink, build_processed_events
from urbanmove_shared.config import Settings, env_secret, env_str
from urbanmove_shared.logging import configure_logging
from urbanmove_shared.ports import MetricsSink, ProcessedEvents
from urbanmove_shared.service_token import ISSUER_MAINTENANCE_DETECTOR, ServiceTokenSigner

SERVICE = "maintenance-detector"  # también la tabla de eventos procesados (<RESOURCE_PREFIX>maintenance-detector)
# Más que el timeout de la Lambda (40 s) y menos que el visibility timeout de la cola (240 s): si muere a mitad, el
# reintento encuentra la reserva del evento caducada.
LEASE_SEGUNDOS = 60


def build(env: Mapping[str, str]) -> tuple[ProcessedEvents, Maintenance, MetricsSink]:
    """Falla con `ConfigError` o `ValueError` si falta algo o no es válido."""
    # Obligatoria, aunque Settings tenga valor por defecto: si se olvidara, se aceptaría la clave de ejemplo y los
    # eventos procesados se quedarían en memoria.
    env_str(env, "BACKEND")
    settings = Settings.from_env({"SERVICE_NAME": SERVICE, **env})
    if settings.backend == "aws":
        env_str(env, "ENVIRONMENT")  # es una dimensión de las métricas: con "local" no las verían las alarmas
    configure_logging(settings)
    clave = env_secret(env, "DETECTOR_TOKEN_KEY", settings.backend, obligatorio=True)
    signer = ServiceTokenSigner(clave, ISSUER_MAINTENANCE_DETECTOR, build_clock(settings))
    maintenance = HttpMaintenance(env_str(env, "MAINTENANCE_URL"), lambda: {"X-Service-Token": signer.sign()})
    return (build_processed_events(settings, f"{settings.resource_prefix}{SERVICE}", LEASE_SEGUNDOS), maintenance,
            build_metrics_sink(settings))


_DEPENDENCIAS: tuple[ProcessedEvents, Maintenance, MetricsSink] | None = None


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    # Se crean una vez y se reutilizan mientras el entorno de la Lambda siga "caliente". Si la configuración falla,
    # la ejecución también: los mensajes vuelven a la cola.
    global _DEPENDENCIAS
    if _DEPENDENCIAS is None:
        _DEPENDENCIAS = build(os.environ)
    return detect(event["Records"], *_DEPENDENCIAS)
