"""Modelo de Mantenimiento: una orden por tarea. Un vehículo puede pasar de una orden a otra sin volver al servicio."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class VehicleType(str, Enum):
    BIKE = "bike"
    SCOOTER = "scooter"


class VehicleState(str, Enum):
    """Los 9 estados del vehículo (plan §4). Su dueño es Disponibilidad."""
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    IN_USE = "IN_USE"
    LOW_BATTERY = "LOW_BATTERY"
    WITHDRAWN = "WITHDRAWN"
    CHARGING = "CHARGING"
    REPAIRING = "REPAIRING"
    READY_FOR_SERVICE = "READY_FOR_SERVICE"
    RETIRED = "RETIRED"


WITHDRAWABLE = frozenset({VehicleState.AVAILABLE, VehicleState.LOW_BATTERY})


class OrderReason(str, Enum):
    LOW_BATTERY = "LOW_BATTERY"
    BREAKDOWN = "BREAKDOWN"
    REVIEW_DUE = "REVIEW_DUE"  # demasiado tiempo o uso desde la última revisión; lo detecta Telemetría


# Qué se atiende antes cuando un vehículo tiene varios avisos pendientes.
PRIORITY = (OrderReason.BREAKDOWN, OrderReason.LOW_BATTERY, OrderReason.REVIEW_DUE)


class OrderStatus(str, Enum):
    """Ciclo de la orden. Cada flecha es un endpoint y un evento; entre paréntesis, el estado del vehículo (plan §4).

    CREATED -> WITHDRAWN (WITHDRAWN) -> IN_PROGRESS (CHARGING o REPAIRING)
            -> COMPLETED (READY_FOR_SERVICE) -> RETURNED (AVAILABLE)

    Si aparece una avería, la orden pasa de IN_PROGRESS a REPLACED y la sigue otra, que nace en IN_PROGRESS con la
    reparación. El vehículo no vuelve al servicio entre las dos: va de CHARGING a REPAIRING, o repite REPAIRING si
    era una revisión. El plan §4 aún no recoge esas transiciones: Disponibilidad debe admitirlas.

    Lo mismo pasa al terminar la tarea si han llegado otros avisos (`Notice`): IN_PROGRESS -> REPLACED, y la sigue
    una orden con la tarea del aviso más urgente ya empezada.
    """
    CREATED = "CREATED"
    WITHDRAWN = "WITHDRAWN"      # el vehículo ya no está disponible
    IN_PROGRESS = "IN_PROGRESS"  # la tarea está empezada
    COMPLETED = "COMPLETED"      # el vehículo funciona, pendiente de volver al servicio
    RETURNED = "RETURNED"        # el vehículo vuelve a estar disponible; la orden se cierra
    REPLACED = "REPLACED"        # cerrada, pero el vehículo sigue en mantenimiento con `next_order_id`


CLOSED = frozenset({OrderStatus.RETURNED, OrderStatus.REPLACED})


class MaintenanceTask(str, Enum):
    RECHARGE = "RECHARGE"
    REPAIR = "REPAIR"
    REVIEW = "REVIEW"


# La tarea que le toca a cada orden, según su motivo.
TASK_FOR = {
    OrderReason.LOW_BATTERY: MaintenanceTask.RECHARGE,
    OrderReason.BREAKDOWN: MaintenanceTask.REPAIR,
    OrderReason.REVIEW_DUE: MaintenanceTask.REVIEW,
}


class TaskStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"  # se dejó sin terminar porque otra orden sustituyó a la suya


class TaskResult(str, Enum):
    """Lo que sale al verificar el vehículo entero, no solo lo que se le ha hecho."""
    OK = "OK"          # se puede volver a usar
    FAILED = "FAILED"  # sigue sin estar en condiciones: la tarea continúa


@dataclass(frozen=True)
class Task:
    """Lo que se le hace al vehículo. Una por orden."""
    task_id: str
    kind: MaintenanceTask
    status: TaskStatus
    started_by: str
    started_at: datetime
    completed_at: datetime | None = None
    description: str | None = None
    # La última verificación; None mientras no haya ninguna.
    result: TaskResult | None = None
    verified_by: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class Notice:
    """Otra orden pedida para el vehículo con esta ya abierta. Se abre al acabar esta."""
    reason: OrderReason
    detected_at: datetime
    description: str | None = None


@dataclass(frozen=True)
class Order:
    order_id: str
    vehicle_id: str
    vehicle_type: VehicleType
    zone_id: str
    reason: OrderReason
    status: OrderStatus
    created_by: str
    created_at: datetime
    updated_at: datetime
    description: str | None = None
    task: Task | None = None  # None hasta que se empieza
    withdrawn_by: str | None = None
    completed_by: str | None = None
    returned_by: str | None = None
    previous_order_id: str | None = None  # la orden de la que nació
    next_order_id: str | None = None      # la que nació al cerrar esta
    notices: tuple[Notice, ...] = ()      # como mucho uno por motivo; no se borran al cerrar la orden


@dataclass(frozen=True)
class OrderPage:
    orders: list[Order]
    next_cursor: str | None  # None = no hay más


# Lo que devuelve `cursor_of`: fecha y order_id.
CURSOR_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z_[0-9a-f-]{36}$"


def cursor_of(order: Order) -> str:
    """Posición de la orden en los listados. Ordena por fecha porque el formato tiene ancho fijo."""
    return f"{order.created_at:%Y-%m-%dT%H:%M:%S.%fZ}_{order.order_id}"
