"""Puertos del servicio de Zonas: lo que necesita del exterior.

Las implementaciones van en adapters/ (en memoria para tests, DynamoDB en AWS).
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.zone import Zone


@runtime_checkable
class ZoneRepository(Protocol):
    def get(self, zone_id: UUID) -> Zone | None:
        """Devuelve la zona, también si está inactiva. None si no existe."""
        ...

    def list_all(self) -> list[Zone]:
        ...

    def save(self, zone: Zone, events: list[Envelope]) -> None:
        """Guarda la zona y sus eventos pendientes (filas de outbox) de forma atómica:
        o se guarda todo o no se guarda nada. En DynamoDB, una sola transacción."""
        ...
