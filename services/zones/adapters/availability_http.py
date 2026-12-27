"""Adaptador HTTP de `ParkingOccupancy`: pregunta a Disponibilidad qué hay aparcado en una zona."""
from __future__ import annotations

import logging
from uuid import UUID

import httpx
from urbanmove_shared.logging import get_correlation_id

from domain.zone import VehicleType
from ports import OccupancyUnavailable

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 2  # hay una persona esperando la respuesta


class HttpParkingOccupancy:
    """Cumple `ParkingOccupancy`. Ante cualquier duda (no responde, no conoce la zona o la respuesta
    no se entiende) lanza OccupancyUnavailable: nunca supone que la zona está vacía."""

    def __init__(self, base_url: str, client: httpx.Client | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def parked_by_type(self, zone_id: UUID) -> dict[VehicleType, int]:
        # Siempre /parking: la ruta sin /parking cuenta como demanda.
        url = f"{self._base_url}/availability/zones/{zone_id}/parking"
        correlation_id = get_correlation_id()
        headers = {"X-Correlation-Id": correlation_id} if correlation_id else {}
        try:
            response = self._client.get(url, headers=headers)
            response.raise_for_status()
            return {VehicleType(tipo): int(n) for tipo, n in response.json()["parked"].items()}
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            logger.warning("no se pudo consultar la ocupación: %s", error, extra={"zone_id": str(zone_id)})
            raise OccupancyUnavailable("Disponibilidad no ha dado una respuesta válida") from error
