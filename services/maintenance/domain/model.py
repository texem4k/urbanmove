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
    """Ciclo del plan (§4). Por ahora las órdenes solo se crean: faltan las transiciones."""
    CREATED = "CREATED"
    WITHDRAWN = "WITHDRAWN"      # el vehículo ya no está disponible
    IN_PROGRESS = "IN_PROGRESS"  # hay una tarea empezada
    COMPLETED = "COMPLETED"      # trabajo terminado, pendiente de volver al servicio
    RETURNED = "RETURNED"        # el vehículo vuelve a estar disponible; la orden se cierra


ADMITEN_TAREAS = frozenset({OrderStatus.CREATED, OrderStatus.WITHDRAWN, OrderStatus.IN_PROGRESS})


class TaskKind(str, Enum):
    RECHARGE = "RECHARGE"
    REPAIR = "REPAIR"
    REVIEW = "REVIEW"


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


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


@dataclass(frozen=True)
class Task:
    task_id: str
    order_id: str
    kind: TaskKind
    status: TaskStatus
    created_by: str
    created_at: datetime
    description: str | None = None


@dataclass(frozen=True)
class OrderPage:
    orders: list[Order]
    next_cursor: str | None  # None = no hay más


def cursor_of(order: Order) -> str:
    """Posición de la orden en los listados. Ordena por fecha porque el formato tiene ancho fijo."""
    return f"{order.created_at:%Y-%m-%dT%H:%M:%S.%fZ}_{order.order_id}"
