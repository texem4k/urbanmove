"""Máquina de estados del vehículo (tabla de §4 del plan), como función pura.

`next_status` recibe la situación actual y un evento, y devuelve la nueva. No guarda nada, no
publica nada y no conoce SQS ni DynamoDB.
"""

from dataclasses import dataclass
from enum import Enum


class IllegalTransition(Exception):
    """El evento no se puede aplicar al vehículo en su estado actual."""


class VehicleState(str, Enum):
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    IN_USE = "IN_USE"
    LOW_BATTERY = "LOW_BATTERY"
    WITHDRAWN = "WITHDRAWN"
    CHARGING = "CHARGING"
    REPAIRING = "REPAIRING"
    READY_FOR_SERVICE = "READY_FOR_SERVICE"
    RETIRED = "RETIRED"


class MaintenanceTask(str, Enum):
    """Tipo de tarea de `MaintenanceTaskStarted`: decide entre CHARGING y REPAIRING."""

    CHARGE = "CHARGE"
    REPAIR = "REPAIR"
    INSPECTION = "INSPECTION"


VEHICLE_REGISTERED = "VehicleRegistered"
VEHICLE_RESERVED = "VehicleReserved"
RESERVATION_CANCELLED = "ReservationCancelled"
RESERVATION_EXPIRED = "ReservationExpired"
RIDE_STARTED = "RideStarted"
RIDE_FINISHED = "RideFinished"
VEHICLE_BATTERY_LOW = "VehicleBatteryLow"
VEHICLE_WITHDRAWN = "VehicleWithdrawnForMaintenance"
MAINTENANCE_TASK_STARTED = "MaintenanceTaskStarted"
MAINTENANCE_COMPLETED = "MaintenanceCompleted"
VEHICLE_RETURNED = "VehicleReturnedToService"
VEHICLE_RETIRED = "VehicleRetired"

_S = VehicleState
_T = MaintenanceTask

# Con el vehículo en manos de un usuario, el aviso de batería baja se anota y se aplica al soltarlo.
_HELD_BY_USER = frozenset({_S.RESERVED, _S.IN_USE})

# (estado actual, evento, tarea) -> estado nuevo. Estado None = el vehículo aún no existe.
# Lo que no está aquí es ilegal.
_TRANSITIONS: dict[tuple[VehicleState | None, str, MaintenanceTask | None], VehicleState] = {
    (None, VEHICLE_REGISTERED, None): _S.AVAILABLE,
    (_S.AVAILABLE, VEHICLE_RESERVED, None): _S.RESERVED,
    (_S.RESERVED, RESERVATION_CANCELLED, None): _S.AVAILABLE,
    (_S.RESERVED, RESERVATION_EXPIRED, None): _S.AVAILABLE,
    (_S.RESERVED, RIDE_STARTED, None): _S.IN_USE,
    (_S.IN_USE, RIDE_FINISHED, None): _S.AVAILABLE,
    (_S.AVAILABLE, VEHICLE_BATTERY_LOW, None): _S.LOW_BATTERY,
    # Avisos que ya no aportan nada: se aceptan sin cambiar nada. Si se rechazaran, un reintento
    # podría aplicarlos más tarde y retirar un vehículo recién cargado. READY_FOR_SERVICE no está
    # a propósito: ahí un aviso puede ser una batería que ha quedado mal.
    (_S.LOW_BATTERY, VEHICLE_BATTERY_LOW, None): _S.LOW_BATTERY,
    (_S.WITHDRAWN, VEHICLE_BATTERY_LOW, None): _S.WITHDRAWN,
    (_S.CHARGING, VEHICLE_BATTERY_LOW, None): _S.CHARGING,
    (_S.REPAIRING, VEHICLE_BATTERY_LOW, None): _S.REPAIRING,
    (_S.RETIRED, VEHICLE_BATTERY_LOW, None): _S.RETIRED,
    (_S.RESERVED, VEHICLE_BATTERY_LOW, None): _S.RESERVED,
    (_S.IN_USE, VEHICLE_BATTERY_LOW, None): _S.IN_USE,
    (_S.AVAILABLE, VEHICLE_WITHDRAWN, None): _S.WITHDRAWN,
    (_S.LOW_BATTERY, VEHICLE_WITHDRAWN, None): _S.WITHDRAWN,
    (_S.WITHDRAWN, MAINTENANCE_TASK_STARTED, _T.CHARGE): _S.CHARGING,
    (_S.WITHDRAWN, MAINTENANCE_TASK_STARTED, _T.REPAIR): _S.REPAIRING,
    (_S.WITHDRAWN, MAINTENANCE_TASK_STARTED, _T.INSPECTION): _S.REPAIRING,
    (_S.CHARGING, MAINTENANCE_COMPLETED, None): _S.READY_FOR_SERVICE,
    (_S.REPAIRING, MAINTENANCE_COMPLETED, None): _S.READY_FOR_SERVICE,
    (_S.READY_FOR_SERVICE, VEHICLE_RETURNED, None): _S.AVAILABLE,
    (_S.AVAILABLE, VEHICLE_RETIRED, None): _S.RETIRED,
    (_S.LOW_BATTERY, VEHICLE_RETIRED, None): _S.RETIRED,
    (_S.WITHDRAWN, VEHICLE_RETIRED, None): _S.RETIRED,
    (_S.CHARGING, VEHICLE_RETIRED, None): _S.RETIRED,
    (_S.REPAIRING, VEHICLE_RETIRED, None): _S.RETIRED,
    (_S.READY_FOR_SERVICE, VEHICLE_RETIRED, None): _S.RETIRED,
}


@dataclass(frozen=True)
class OperationalStatus:
    state: VehicleState
    low_battery_pending: bool = False

    def __post_init__(self) -> None:
        if self.low_battery_pending and self.state not in _HELD_BY_USER:
            raise ValueError(f"{self.state.value} no admite un aviso de batería baja pendiente")


def next_status(
    current: OperationalStatus | None,
    event_type: str,
    task: MaintenanceTask | None = None,
) -> OperationalStatus:
    """Situación tras aplicar el evento. `current` es None si el vehículo aún no existe."""
    state = current.state if current else None
    new_state = _TRANSITIONS.get((state, event_type, task))
    if new_state is None:
        origen = state.value if state else "sin alta"
        detalle = f" ({task.value})" if task else ""
        raise IllegalTransition(f"{event_type}{detalle} no es aplicable a un vehículo {origen}")

    pending = event_type == VEHICLE_BATTERY_LOW or (current is not None and current.low_battery_pending)
    if new_state in _HELD_BY_USER:
        return OperationalStatus(new_state, low_battery_pending=pending)
    if pending and new_state is _S.AVAILABLE:
        return OperationalStatus(_S.LOW_BATTERY)
    return OperationalStatus(new_state)
