"""Vehículo visto por Disponibilidad: su situación operativa y la zona donde está aparcado."""

from dataclasses import dataclass, replace
from enum import Enum
from uuid import UUID

from domain.state_machine import (
    IllegalTransition,
    MaintenanceTask,
    OperationalStatus,
    VehicleEventType,
    VehicleState,
    next_status,
)


class InvalidVehicle(ValueError):
    """Los datos del vehículo incumplen una invariante del dominio."""


class VehicleType(str, Enum):
    BIKE = "bike"
    SCOOTER = "scooter"


# Estados en los que el vehículo está en la calle ocupando plaza en una zona.
PARKED_STATES = frozenset({VehicleState.AVAILABLE, VehicleState.RESERVED, VehicleState.LOW_BATTERY})

# Un vehículo reservado no se mueve: hay un usuario que cuenta con encontrarlo en su zona.
RELOCATABLE_STATES = PARKED_STATES - {VehicleState.RESERVED}


@dataclass(frozen=True)
class Vehicle:
    """Tiene zona si, y solo si, está aparcado: ni en un viaje, ni en el taller, ni de baja hay zona."""

    id: UUID
    vehicle_type: VehicleType
    status: OperationalStatus
    zone_id: UUID | None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise InvalidVehicle("el id debe ser un UUID")
        if not isinstance(self.vehicle_type, VehicleType):
            raise InvalidVehicle("vehicle_type debe ser un VehicleType")
        if self.zone_id is not None and not isinstance(self.zone_id, UUID):
            raise InvalidVehicle("zone_id debe ser un UUID")
        if self.is_parked and self.zone_id is None:
            raise InvalidVehicle(f"un vehículo {self.status.state.value} debe tener zona")
        if not self.is_parked and self.zone_id is not None:
            raise InvalidVehicle(f"un vehículo {self.status.state.value} no puede tener zona")

    @property
    def is_parked(self) -> bool:
        return self.status.state in PARKED_STATES


def register(
    vehicle_id: UUID, vehicle_type: VehicleType, event_type: VehicleEventType, zone_id: UUID | None
) -> Vehicle:
    """Primer evento de un vehículo desconocido. Solo es legal si es el alta."""
    return Vehicle(vehicle_id, vehicle_type, next_status(None, event_type), zone_id)


def apply_event(
    vehicle: Vehicle,
    event_type: VehicleEventType,
    *,
    task: MaintenanceTask | None = None,
    zone_id: UUID | None = None,
) -> Vehicle:
    """Aplica un cambio de estado.

    `zone_id` solo se usa cuando el vehículo vuelve a la calle (fin de viaje o de mantenimiento).
    Si ya estaba aparcado conserva su zona, aunque el evento traiga otra.
    """
    status = next_status(vehicle.status, event_type, task)
    if status.state not in PARKED_STATES:
        nueva_zona = None
    elif vehicle.is_parked:
        nueva_zona = vehicle.zone_id
    else:
        nueva_zona = zone_id
    return replace(vehicle, status=status, zone_id=nueva_zona)


def relocate(vehicle: Vehicle, zone_id: UUID) -> Vehicle:
    """Recolocación completada: cambia la zona, no el estado."""
    if vehicle.status.state not in RELOCATABLE_STATES:
        raise IllegalTransition(f"no se puede recolocar un vehículo {vehicle.status.state.value}")
    return replace(vehicle, zone_id=zone_id)
