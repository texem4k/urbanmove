"""Eventos de Disponibilidad: los que emite y la forma interna de los que recibe.

Lo que emite es el contrato con el lake y el data mart: cualquier cambio hay que acordarlo.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from urbanmove_shared.envelope import Envelope, new_event

from domain.occupancy import ZoneOccupancy
from domain.state_machine import MaintenanceTask
from domain.vehicle import Vehicle, VehicleType

SOURCE = "availability"
AVAILABILITY_CHANGED = "AvailabilityChanged"
AVAILABILITY_SEARCHED = "AvailabilitySearched"

RELOCATION_COMPLETED = "RelocationOrderCompleted"


@dataclass(frozen=True)
class VehicleEvent:
    """Evento recibido sobre un vehículo, ya traducido a tipos del dominio."""

    event_id: str
    event_type: str
    correlation_id: str
    vehicle_id: UUID
    vehicle_type: VehicleType | None = None  # solo hace falta en el alta
    zone_id: UUID | None = None
    task: MaintenanceTask | None = None


def availability_changed(before: Vehicle | None, after: Vehicle, correlation_id: str) -> Envelope:
    """`before` es None en el alta. `zone_id` es null si el vehículo ya no está aparcado."""
    data = {
        "vehicle_id": str(after.id),
        "vehicle_type": after.vehicle_type.value,
        "state": after.status.state.value,
        "previous_state": before.status.state.value if before else None,
        "zone_id": str(after.zone_id) if after.zone_id else None,
        "previous_zone_id": str(before.zone_id) if before and before.zone_id else None,
    }
    return new_event(AVAILABILITY_CHANGED, SOURCE, data, correlation_id=correlation_id)


def availability_searched(zone_id: UUID, occupancy: ZoneOccupancy) -> Envelope:
    """Alguien ha buscado vehículo en la zona. Sin ningún dato del usuario."""
    data = {
        "zone_id": str(zone_id),
        "results_count": sum(occupancy.available.values()),
        "available": {tipo.value: cantidad for tipo, cantidad in occupancy.available.items()},
    }
    return new_event(AVAILABILITY_SEARCHED, SOURCE, data)
