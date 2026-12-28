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

    RECHARGE = "RECHARGE"
    REPAIR = "REPAIR"
    REVIEW = "REVIEW"


class VehicleEventType(str, Enum):
    """Eventos que Disponibilidad recibe sobre un vehículo."""

    REGISTERED = "VehicleRegistered"
    RESERVED = "VehicleReserved"
    RESERVATION_CANCELLED = "ReservationCancelled"
    RESERVATION_EXPIRED = "ReservationExpired"
    RIDE_STARTED = "RideStarted"
    RIDE_FINISHED = "RideFinished"
    BATTERY_LOW = "VehicleBatteryLow"
    WITHDRAWN = "VehicleWithdrawnForMaintenance"
    MAINTENANCE_TASK_STARTED = "MaintenanceTaskStarted"
    MAINTENANCE_COMPLETED = "MaintenanceCompleted"
    RETURNED = "VehicleReturnedToService"
    RETIRED = "VehicleRetired"
    # Cambia la zona, no el estado: no tiene transición.
    RELOCATION_COMPLETED = "RelocationOrderCompleted"


_S = VehicleState
_E = VehicleEventType
_T = MaintenanceTask

# Con el vehículo en manos de un usuario, el aviso de batería baja se anota y se aplica al soltarlo.
_HELD_BY_USER = frozenset({_S.RESERVED, _S.IN_USE})

# (estado actual, evento, tarea) -> estado nuevo. Estado None = el vehículo aún no existe.
# Lo que no está aquí es ilegal.
_TRANSITIONS: dict[tuple[VehicleState | None, VehicleEventType, MaintenanceTask | None], VehicleState] = {
    (None, _E.REGISTERED, None): _S.AVAILABLE,
    (_S.AVAILABLE, _E.RESERVED, None): _S.RESERVED,
    (_S.RESERVED, _E.RESERVATION_CANCELLED, None): _S.AVAILABLE,
    (_S.RESERVED, _E.RESERVATION_EXPIRED, None): _S.AVAILABLE,
    (_S.RESERVED, _E.RIDE_STARTED, None): _S.IN_USE,
    (_S.IN_USE, _E.RIDE_FINISHED, None): _S.AVAILABLE,
    (_S.AVAILABLE, _E.BATTERY_LOW, None): _S.LOW_BATTERY,
    # Avisos que ya no aportan nada: se aceptan sin cambiar nada. Si se rechazaran, un reintento
    # podría aplicarlos más tarde y retirar un vehículo recién cargado. READY_FOR_SERVICE no está
    # a propósito: ahí un aviso puede ser una batería que ha quedado mal.
    (_S.LOW_BATTERY, _E.BATTERY_LOW, None): _S.LOW_BATTERY,
    (_S.WITHDRAWN, _E.BATTERY_LOW, None): _S.WITHDRAWN,
    (_S.CHARGING, _E.BATTERY_LOW, None): _S.CHARGING,
    (_S.REPAIRING, _E.BATTERY_LOW, None): _S.REPAIRING,
    (_S.RETIRED, _E.BATTERY_LOW, None): _S.RETIRED,
    (_S.RESERVED, _E.BATTERY_LOW, None): _S.RESERVED,
    (_S.IN_USE, _E.BATTERY_LOW, None): _S.IN_USE,
    (_S.AVAILABLE, _E.WITHDRAWN, None): _S.WITHDRAWN,
    (_S.LOW_BATTERY, _E.WITHDRAWN, None): _S.WITHDRAWN,
    (_S.WITHDRAWN, _E.MAINTENANCE_TASK_STARTED, _T.RECHARGE): _S.CHARGING,
    (_S.WITHDRAWN, _E.MAINTENANCE_TASK_STARTED, _T.REPAIR): _S.REPAIRING,
    (_S.WITHDRAWN, _E.MAINTENANCE_TASK_STARTED, _T.REVIEW): _S.REPAIRING,
    # En plena recarga o revisión aparece una avería y la tarea pasa a ser una reparación.
    (_S.CHARGING, _E.MAINTENANCE_TASK_STARTED, _T.REPAIR): _S.REPAIRING,
    (_S.REPAIRING, _E.MAINTENANCE_TASK_STARTED, _T.RECHARGE): _S.CHARGING,
    (_S.CHARGING, _E.MAINTENANCE_COMPLETED, None): _S.READY_FOR_SERVICE,
    (_S.REPAIRING, _E.MAINTENANCE_COMPLETED, None): _S.READY_FOR_SERVICE,
    (_S.READY_FOR_SERVICE, _E.RETURNED, None): _S.AVAILABLE,
    (_S.AVAILABLE, _E.RETIRED, None): _S.RETIRED,
    (_S.LOW_BATTERY, _E.RETIRED, None): _S.RETIRED,
    (_S.WITHDRAWN, _E.RETIRED, None): _S.RETIRED,
    (_S.CHARGING, _E.RETIRED, None): _S.RETIRED,
    (_S.REPAIRING, _E.RETIRED, None): _S.RETIRED,
    (_S.READY_FOR_SERVICE, _E.RETIRED, None): _S.RETIRED,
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
    event_type: VehicleEventType,
    task: MaintenanceTask | None = None,
) -> OperationalStatus:
    """Situación tras aplicar el evento. `current` es None si el vehículo aún no existe."""
    state = current.state if current else None
    new_state = _TRANSITIONS.get((state, event_type, task))
    if new_state is None:
        origen = state.value if state else "sin alta"
        detalle = f" ({task.value})" if task else ""
        raise IllegalTransition(f"{event_type.value}{detalle} no es aplicable a un vehículo {origen}")

    pending = event_type == _E.BATTERY_LOW or (current is not None and current.low_battery_pending)
    if new_state in _HELD_BY_USER:
        return OperationalStatus(new_state, low_battery_pending=pending)
    if pending and new_state is _S.AVAILABLE:
        return OperationalStatus(_S.LOW_BATTERY)
    return OperationalStatus(new_state)
