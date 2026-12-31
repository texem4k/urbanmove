"""VehicleCatalog sobre la API de Disponibilidad (`GET /availability/vehicles/{id}`).

OJO: es una llamada síncrona entre servicios, que el plan (§2) no contempla. Decisión del equipo de A:
así Reservas siempre ve el estado actual sin mantener una copia. Coste: si Disponibilidad está caída,
no se puede reservar (503, se puede repetir).
"""
from __future__ import annotations

import uuid
from typing import Any

import httpx

from services.reservations.domain.errors import AvailabilityUnavailable, VehicleNotFound
from services.reservations.domain.model import VehicleInfo
from urbanmove_shared.logging import get_correlation_id, get_logger

TIMEOUT_SEGUNDOS = 2.0  # es una lectura: si tarda más, Disponibilidad tiene un problema
# Cada llamada ocupa uno de los hilos que atienden todas las peticiones. Con este máximo, si
# Disponibilidad se cuelga quedan libres los demás: las llamadas que no caben fallan enseguida.
MAX_LLAMADAS = 10
ESPERA_HUECO_SEGUNDOS = 0.1
logger = get_logger(__name__)


def availability_client(url: str) -> httpx.Client:
    return httpx.Client(
        base_url=url,
        timeout=httpx.Timeout(TIMEOUT_SEGUNDOS, pool=ESPERA_HUECO_SEGUNDOS),
        limits=httpx.Limits(max_connections=MAX_LLAMADAS),
    )


class HttpVehicleCatalog:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def get(self, vehicle_id: str) -> VehicleInfo:
        cabeceras = {"X-Correlation-ID": cid} if (cid := get_correlation_id()) else {}
        try:
            respuesta = self._client.get(f"/availability/vehicles/{vehicle_id}", headers=cabeceras)
        except httpx.HTTPError as exc:
            logger.warning("Disponibilidad no responde", extra={"error": type(exc).__name__})
            raise AvailabilityUnavailable("ahora no se puede reservar; inténtalo más tarde") from None
        if respuesta.status_code == 404:
            raise VehicleNotFound("el vehículo no existe")
        info = _vehiculo(respuesta, vehicle_id) if respuesta.status_code == 200 else None
        if info is None:
            logger.error("respuesta inesperada de Disponibilidad", extra={"status": respuesta.status_code})
            raise AvailabilityUnavailable("ahora no se puede reservar; inténtalo más tarde")
        return info


def _vehiculo(respuesta: httpx.Response, vehicle_id: str) -> VehicleInfo | None:
    """Solo lo que se puede comprobar: estos valores acaban en la reserva y en los eventos."""
    try:
        datos: Any = respuesta.json()
        zona = datos["zone_id"]
        info = VehicleInfo(vehicle_id=str(uuid.UUID(datos["id"])), vehicle_type=datos["vehicle_type"],
                           state=datos["state"], zone_id=None if zona is None else str(uuid.UUID(zona)))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if info.vehicle_id != vehicle_id or not all(isinstance(v, str) and v for v in (info.vehicle_type, info.state)):
        return None
    return info
