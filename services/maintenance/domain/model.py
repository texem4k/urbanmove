"""Modelo de Mantenimiento: una orden agrupa las tareas que necesita un vehículo."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class VehicleType(str, Enum):
    BIKE = "bike"
    SCOOTER = "scooter"


class OrderReason(str, Enum):
    LOW_BATTERY = "LOW_BATTERY"
    BREAKDOWN = "BREAKDOWN"
    ABNORMAL_USE = "ABNORMAL_USE"


class OrderStatus(str, Enum):
    """Ciclo de la orden. Cada paso es un endpoint y un evento; entre paréntesis, el estado del vehículo (plan §4).

    CREATED -> WITHDRAWN (WITHDRAWN) -> IN_PROGRESS (CHARGING o REPAIRING)
            -> COMPLETED (READY_FOR_SERVICE) -> RETURNED (AVAILABLE)
    """
    CREATED = "CREATED"
    WITHDRAWN = "WITHDRAWN"      # el vehículo ya no está disponible
    IN_PROGRESS = "IN_PROGRESS"  # la tarea está empezada
    COMPLETED = "COMPLETED"      # tarea terminada, pendiente de volver al servicio
    RETURNED = "RETURNED"        # el vehículo vuelve a estar disponible; la orden se cierra


class TaskKind(str, Enum):
    RECHARGE = "RECHARGE"
    REPAIR = "REPAIR"
    REVIEW = "REVIEW"


class TaskStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class Task:
    """Lo que se le hace al vehículo. Una por orden: la tabla de estados del plan no encadena tareas."""
    task_id: str
    kind: TaskKind
    status: TaskStatus
    started_by: str
    started_at: datetime
    completed_at: datetime | None = None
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
    task: Task | None = None



@dataclass(frozen=True)
class OrderPage:
    orders: list[Order]
    next_cursor: str | None  # None = no hay más


def cursor_of(order: Order) -> str:
    """Posición de la orden en los listados. Ordena por fecha porque el formato tiene ancho fijo."""
    return f"{order.created_at:%Y-%m-%dT%H:%M:%S.%fZ}_{order.order_id}"
