"""Puertos del servicio de Disponibilidad: lo que necesita del exterior.

Las implementaciones van en adapters/ (en memoria para tests, DynamoDB en AWS). Para publicar
las búsquedas se usa `EventPublisher`, de `urbanmove_shared.ports`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.occupancy import ZoneLimits
from domain.vehicle import Vehicle


class ConcurrentUpdate(Exception):
    """Otro proceso ha guardado el vehículo desde que se cargó. Hay que reintentar el evento."""


@dataclass(frozen=True)
class StoredVehicle:
    """Vehículo guardado y su versión, que sube en 1 cada vez que se guarda."""

    vehicle: Vehicle
    version: int


@runtime_checkable
class AvailabilityRepository(Protocol):
    def was_processed(self, event_id: str) -> bool:
        ...

    def get_vehicle(self, vehicle_id: UUID) -> StoredVehicle | None:
        ...

    def list_by_zone(self, zone_id: UUID) -> list[Vehicle]:
        ...

    def save_vehicle(
        self, vehicle: Vehicle, *, expected_version: int, processed_event_id: str, events: list[Envelope]
    ) -> None:
        """Guarda de forma atómica el vehículo, el id del evento procesado y los eventos
        pendientes (outbox). `expected_version` es la versión cargada, 0 si es nuevo; si ya no
        coincide, lanza ConcurrentUpdate y no guarda nada."""
        ...

    def get_limits(self, zone_id: UUID) -> ZoneLimits | None:
        ...

    def save_limits(self, limits: ZoneLimits, event_timestamp: str) -> bool:
        """Guarda los límites salvo que los guardados vengan de un evento más reciente.
        Devuelve si se han guardado. Comprobar y guardar es una sola operación atómica."""
        ...
