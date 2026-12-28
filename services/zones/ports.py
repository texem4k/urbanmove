"""Puertos del servicio de Zonas: lo que necesita del exterior.

Las implementaciones van en adapters/ (en memoria para tests, DynamoDB en AWS).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.zone import VehicleType, Zone


class OccupancyUnavailable(Exception):
    """No se ha podido consultar la ocupación (por ejemplo, Disponibilidad no responde)."""


class ConcurrentUpdate(Exception):
    """Otra petición ha guardado la zona desde que se cargó. Hay que volver a cargarla."""


@dataclass(frozen=True)
class StoredZone:
    """Zona guardada y su versión, que sube en 1 cada vez que se guarda."""

    zone: Zone
    version: int


@runtime_checkable
class ParkingOccupancy(Protocol):
    def parked_by_type(self, zone_id: UUID) -> dict[VehicleType, int]:
        """Vehículos aparcados en la zona por tipo: los que están AVAILABLE, RESERVED o
        LOW_BATTERY. Un tipo sin vehículos puede faltar. Lo calcula Disponibilidad;
        lanza OccupancyUnavailable si no se puede consultar."""
        ...


@runtime_checkable
class ZoneRepository(Protocol):
    def get(self, zone_id: UUID) -> StoredZone | None:
        """Devuelve la zona con su versión, también si está inactiva. None si no existe."""
        ...

    def list_all(self) -> list[Zone]:
        ...

    def save(self, zone: Zone, events: list[Envelope], *, expected_version: int) -> None:
        """Guarda la zona y sus eventos pendientes (filas de outbox) de forma atómica:
        o se guarda todo o no se guarda nada. En DynamoDB, una sola transacción.
        `expected_version` es la versión cargada, 0 si es nueva; si ya no coincide, lanza
        ConcurrentUpdate y no guarda nada."""
        ...
