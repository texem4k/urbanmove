"""Adaptadores en memoria de los puertos de Zonas, para tests y para arrancar en local sin AWS.

Además de cumplir el puerto, dejan ver lo que ha pasado (`save_calls`, `queries`) y
simular fallos (`unavailable`), para que los tests lo comprueben.
"""
from __future__ import annotations

from threading import Lock
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.zone import VehicleType, Zone
from ports import ConcurrentUpdate, OccupancyUnavailable, StoredZone


class InMemoryZoneRepository:
    """Cumple `ZoneRepository`: dict de zonas y registro de cada guardado.
    El lock hace falta porque FastAPI atiende las peticiones en hilos distintos."""

    def __init__(self) -> None:
        self.zones: dict[UUID, StoredZone] = {}
        self.save_calls: list[tuple[Zone, list[Envelope]]] = []
        self._lock = Lock()

    def get(self, zone_id: UUID) -> StoredZone | None:
        return self.zones.get(zone_id)

    def list_all(self) -> list[Zone]:
        with self._lock:
            return [stored.zone for stored in self.zones.values()]

    def save(self, zone: Zone, events: list[Envelope], *, expected_version: int) -> None:
        with self._lock:
            actual = self.zones.get(zone.id)
            if (actual.version if actual else 0) != expected_version:
                raise ConcurrentUpdate(f"la zona {zone.id} ha cambiado mientras se modificaba; vuelve a intentarlo")
            self.save_calls.append((zone, list(events)))
            self.zones[zone.id] = StoredZone(zone, expected_version + 1)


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
