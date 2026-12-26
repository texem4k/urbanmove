"""VehicleStatusReader sobre la API de Disponibilidad.

OJO: es una llamada síncrona entre servicios, excepción al plan §2, que solo admite Viajes -> Reservas.
Motivo: el plan §4 encarga a Mantenimiento validar la retirada, y Disponibilidad es la dueña del estado.
Una copia local alimentada por eventos añadiría más retraso al que ya pueda llevar Disponibilidad.
Si Disponibilidad está caída no se puede retirar un vehículo, pero todo lo demás funciona.

Contrato supuesto, por confirmar cuando exista Disponibilidad: `GET /availability/vehicles/{id}`, con el
token de quien hace la petición, responde 200 y `{"status": "<uno de los 9 estados>"}`, o 404 si no existe.
"""
from __future__ import annotations

import httpx

from services.maintenance.domain.errors import AvailabilityUnavailable
from services.maintenance.domain.model import VehicleStatus
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.middleware import CORRELATION_HEADER
from urbanmove_shared.ports import Actor

TIMEOUT_SEGUNDOS = 3.0
# Cada llamada ocupa uno de los hilos que atienden todas las peticiones. Con este máximo, si
# Disponibilidad se cuelga quedan libres los demás: las llamadas que no caben fallan enseguida.
MAX_LLAMADAS = 10
ESPERA_HUECO_SEGUNDOS = 0.1
logger = get_logger(__name__)


def availability_client(url: str) -> httpx.Client:
    return httpx.Client(base_url=url, timeout=httpx.Timeout(TIMEOUT_SEGUNDOS, pool=ESPERA_HUECO_SEGUNDOS),
                        limits=httpx.Limits(max_connections=MAX_LLAMADAS))


class HttpVehicleStatus:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def status_of(self, actor: Actor, vehicle_id: str) -> VehicleStatus | None:
        cabeceras = {"Authorization": f"Bearer {actor.access_token}"}
        if correlation_id := get_correlation_id():
            cabeceras[CORRELATION_HEADER] = correlation_id
        try:
            respuesta = self._client.get(f"/availability/vehicles/{vehicle_id}", headers=cabeceras)
        except httpx.HTTPError as exc:
            logger.warning("Disponibilidad no responde", extra={"error": type(exc).__name__})
            raise _no_disponible() from None
        if respuesta.status_code == 404:
            return None
        try:
            if respuesta.status_code == 200:
                return VehicleStatus(respuesta.json()["status"])
        except (ValueError, KeyError, TypeError):  # no es JSON, o no con la forma del contrato
            pass
        logger.error("respuesta inesperada de Disponibilidad", extra={"status": respuesta.status_code})
        raise _no_disponible()


def _no_disponible() -> AvailabilityUnavailable:
    return AvailabilityUnavailable("ahora no se puede comprobar el estado del vehículo; inténtalo más tarde")
