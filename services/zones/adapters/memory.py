"""Adaptadores en memoria de los puertos de Zonas, para tests y para arrancar en local sin AWS.

Además de cumplir el puerto, dejan ver lo que ha pasado (`save_calls`, `queries`) y
simular fallos (`unavailable`), para que los tests lo comprueben.
"""
from __future__ import annotations

from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.zone import VehicleType, Zone
from ports import OccupancyUnavailable


class InMemoryZoneRepository:
    """Cumple `ZoneRepository`: dict de zonas y registro de cada llamada a save."""

    def __init__(self) -> None:
        self.zones: dict[UUID, Zone] = {}
        self.save_calls: list[tuple[Zone, list[Envelope]]] = []

    def get(self, zone_id: UUID) -> Zone | None:
        return self.zones.get(zone_id)

    def list_all(self) -> list[Zone]:
        return list(self.zones.values())

    def save(self, zone: Zone, events: list[Envelope]) -> None:
        self.save_calls.append((zone, list(events)))
        self.zones[zone.id] = zone


class InMemoryParkingOccupancy:
    """Cumple `ParkingOccupancy`: vehículos aparcados por zona y registro de consultas.
    Con `unavailable = True` simula que Disponibilidad no responde."""

    def __init__(self) -> None:
        self.parked: dict[UUID, dict[VehicleType, int]] = {}
        self.unavailable = False
        self.queries: list[UUID] = []

    def parked_by_type(self, zone_id: UUID) -> dict[VehicleType, int]:
        self.queries.append(zone_id)
        if self.unavailable:
            raise OccupancyUnavailable("Disponibilidad no responde")
        return dict(self.parked.get(zone_id, {}))
