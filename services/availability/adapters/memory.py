"""Adaptador en memoria de `AvailabilityRepository`, para tests y para arrancar en local sin AWS."""
from __future__ import annotations

from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.occupancy import ZoneLimits
from domain.vehicle import Vehicle
from ports import ConcurrentUpdate, StoredVehicle


class InMemoryAvailabilityRepository:
    """`outbox` y `processed` quedan a la vista para que los tests los comprueben."""

    def __init__(self) -> None:
        self.vehicles: dict[UUID, StoredVehicle] = {}
        self.processed: set[str] = set()
        self.outbox: list[Envelope] = []
        self._limits: dict[UUID, tuple[ZoneLimits, str]] = {}

    def was_processed(self, event_id: str) -> bool:
        return event_id in self.processed

    def get_vehicle(self, vehicle_id: UUID) -> StoredVehicle | None:
        return self.vehicles.get(vehicle_id)

    def list_by_zone(self, zone_id: UUID) -> list[Vehicle]:
        return [s.vehicle for s in self.vehicles.values() if s.vehicle.zone_id == zone_id]

    def save_vehicle(
        self, vehicle: Vehicle, *, expected_version: int, processed_event_id: str, events: list[Envelope]
    ) -> None:
        actual = self.vehicles.get(vehicle.id)
        if (actual.version if actual else 0) != expected_version:
            raise ConcurrentUpdate(f"el vehículo {vehicle.id} ha cambiado")
        self.vehicles[vehicle.id] = StoredVehicle(vehicle, expected_version + 1)
        self.processed.add(processed_event_id)
        self.outbox.extend(events)

    def get_limits(self, zone_id: UUID) -> ZoneLimits | None:
        guardado = self._limits.get(zone_id)
        return guardado[0] if guardado else None

    def save_limits(self, limits: ZoneLimits, event_timestamp: str) -> bool:
        guardado = self._limits.get(limits.zone_id)
        # El formato del timestamp es fijo y en UTC, así que comparar los textos compara las fechas.
        if guardado and event_timestamp < guardado[1]:
            return False
        self._limits[limits.zone_id] = (limits, event_timestamp)
        return True
