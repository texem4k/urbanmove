"""VehicleCatalog sobre la API de Disponibilidad (`GET /availability/vehicles/{id}`).

OJO: es una llamada síncrona entre servicios, que el plan (§2) no contempla (pendiente de acordar con B). Decisión de A:
así Reservas siempre ve el estado actual sin mantener una copia. Coste: si Disponibilidad está caída,
no se puede reservar (503, se puede repetir).
"""
from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from services.reservations.domain.errors import AvailabilityUnavailable, VehicleNotFound
from services.reservations.domain.model import VehicleInfo
from urbanmove_shared.logging import get_correlation_id, get_logger

# Es una lectura: si tarda más, Disponibilidad tiene un problema. httpx aplica su timeout a cada fase
# (conectar, cada trozo leído) por separado; el plazo total corta la lectura aunque los trozos lleguen a goteo.
TIMEOUT_FASE_SEGUNDOS = 1.0
PLAZO_TOTAL_SEGUNDOS = 2.0
MAX_BYTES = 4096  # la respuesta es un vehículo: unos pocos cientos de bytes
TIPOS = frozenset({"bike", "scooter"})  # VehicleType de Disponibilidad
ESTADO = re.compile(r"[A-Z_]{1,32}")  # Disponibilidad puede añadir estados: solo se comprueba la forma
# Cada llamada ocupa uno de los hilos que atienden todas las peticiones. Con este máximo, si
# Disponibilidad se cuelga quedan libres los demás: las llamadas que no caben fallan enseguida.
MAX_LLAMADAS = 10
ESPERA_HUECO_SEGUNDOS = 0.1
logger = get_logger(__name__)


def availability_client(url: str) -> httpx.Client:
    return httpx.Client(
        base_url=url,
        timeout=httpx.Timeout(TIMEOUT_FASE_SEGUNDOS, pool=ESPERA_HUECO_SEGUNDOS),
        limits=httpx.Limits(max_connections=MAX_LLAMADAS),
    )


class _Excedida(Exception):
    """La respuesta pasó del plazo total o del tamaño máximo."""


class HttpVehicleCatalog:
    def __init__(self, client: httpx.Client, reloj: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._reloj = reloj

    def get(self, vehicle_id: str) -> VehicleInfo:
        cabeceras = {"X-Correlation-ID": cid} if (cid := get_correlation_id()) else {}
        limite = self._reloj() + PLAZO_TOTAL_SEGUNDOS
        try:
            with self._client.stream("GET", f"/availability/vehicles/{vehicle_id}", headers=cabeceras) as respuesta:
                estado = respuesta.status_code
                cuerpo = self._leer(respuesta, limite) if estado == 200 else b""
        except (httpx.HTTPError, _Excedida) as exc:
            logger.warning("Disponibilidad no responde a tiempo", extra={"error": type(exc).__name__})
            raise AvailabilityUnavailable("ahora no se puede reservar; inténtalo más tarde") from None
        # OJO: hasta que Disponibilidad distinga su 404 con un `code`, cualquier 404 suyo (también una ruta
        # mal configurada) se toma como que el vehículo no existe.
        if estado == 404:
            raise VehicleNotFound("el vehículo no existe")
        info = _vehiculo(cuerpo, vehicle_id) if estado == 200 else None
        if info is None:
            logger.error("respuesta inesperada de Disponibilidad", extra={"status": estado})
            raise AvailabilityUnavailable("ahora no se puede reservar; inténtalo más tarde")
        return info

    def _leer(self, respuesta: httpx.Response, limite: float) -> bytes:
        trozos: list[bytes] = []
        leidos = 0
        for trozo in respuesta.iter_bytes():
            leidos += len(trozo)
            if leidos > MAX_BYTES or self._reloj() > limite:
                raise _Excedida()
            trozos.append(trozo)
        return b"".join(trozos)


def _vehiculo(cuerpo: bytes, vehicle_id: str) -> VehicleInfo | None:
    """Solo lo que se puede comprobar: estos valores acaban en la reserva y en los eventos."""
    try:
        datos: Any = json.loads(cuerpo)
        zona, tipo, estado = datos["zone_id"], datos["vehicle_type"], datos["state"]
        info = VehicleInfo(vehicle_id=str(uuid.UUID(datos["id"])), vehicle_type=tipo, state=estado,
                           zone_id=None if zona is None else str(uuid.UUID(zona)))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    tipo_valido = isinstance(tipo, str) and tipo in TIPOS
    estado_valido = isinstance(estado, str) and ESTADO.fullmatch(estado) is not None
    return info if info.vehicle_id == vehicle_id and tipo_valido and estado_valido else None
