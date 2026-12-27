"""Adaptador en memoria de `AvailabilityRepository`, para tests y para arrancar en local sin AWS."""
from __future__ import annotations

from threading import Lock
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.occupancy import ZoneLimits
from domain.vehicle import Vehicle
from ports import ConcurrentUpdate, StoredVehicle


class InMemoryAvailabilityRepository:
    """`outbox` y `processed` quedan a la vista para que los tests los comprueben.

    `_by_zone` agrupa los vehículos aparcados por zona, como hará el índice de DynamoDB: así
    consultar una zona no recorre toda la flota. Solo lo modifica `save_vehicle`.
    El lock hace falta porque la API y el consumidor usan el repositorio desde hilos distintos.
    """

    def __init__(self) -> None:
        self.vehicles: dict[UUID, StoredVehicle] = {}
        self.processed: set[str] = set()
        self.outbox: list[Envelope] = []
        self._by_zone: dict[UUID, dict[UUID, Vehicle]] = {}
        self._limits: dict[UUID, tuple[ZoneLimits, str]] = {}
        self._lock = Lock()

    def was_processed(self, event_id: str) -> bool:
        return event_id in self.processed

    def get_vehicle(self, vehicle_id: UUID) -> StoredVehicle | None:
        return self.vehicles.get(vehicle_id)

    def list_by_zone(self, zone_id: UUID) -> list[Vehicle]:
        with self._lock:
            return list(self._by_zone.get(zone_id, {}).values())

    def save_vehicle(
        self, vehicle: Vehicle, *, expected_version: int, processed_event_id: str, events: list[Envelope]
    ) -> None:
        with self._lock:
            actual = self.vehicles.get(vehicle.id)
            if (actual.version if actual else 0) != expected_version:
                raise ConcurrentUpdate(f"el vehículo {vehicle.id} ha cambiado")
            if actual and actual.vehicle.zone_id is not None:
                del self._by_zone[actual.vehicle.zone_id][vehicle.id]
            if vehicle.zone_id is not None:
                self._by_zone.setdefault(vehicle.zone_id, {})[vehicle.id] = vehicle
            self.vehicles[vehicle.id] = StoredVehicle(vehicle, expected_version + 1)
            self.processed.add(processed_event_id)
            self.outbox.extend(events)

    def get_limits(self, zone_id: UUID) -> ZoneLimits | None:
        guardado = self._limits.get(zone_id)
        return guardado[0] if guardado else None

    def save_limits(self, limits: ZoneLimits, event_timestamp: str) -> bool:
        with self._lock:
            guardado = self._limits.get(limits.zone_id)
            # El formato del timestamp es fijo y en UTC, así que comparar los textos compara las fechas.
            if guardado and event_timestamp < guardado[1]:
                return False
            self._limits[limits.zone_id] = (limits, event_timestamp)
            return True
