"""Casos de uso de Mantenimiento. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from services.maintenance.domain.errors import Forbidden, InvalidTransition, OrderNotFound
from services.maintenance.domain.model import (Order, OrderPage, OrderReason, OrderStatus, Task, TaskKind, TaskStatus,
                                               VehicleType)
from services.maintenance.ports import MaintenanceRepository
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Actor, Clock

SOURCE = "maintenance"
ROLES = frozenset({"maintenance", "admin"})


class MaintenanceService:
    def __init__(self, repository: MaintenanceRepository, clock: Clock) -> None:
        self._repository = repository
        self._clock = clock

    def create_order(self, actor: Actor, vehicle_id: str, vehicle_type: VehicleType, zone_id: str,
                     reason: OrderReason, description: str | None = None) -> Order:
        """Solo puede haber una orden abierta por vehículo: si ya la hay, lanza OrderAlreadyOpen."""
        _exigir_rol(actor)
        ahora = self._clock.now()
        order = Order(order_id=str(uuid.uuid4()), vehicle_id=vehicle_id, vehicle_type=vehicle_type,
                      zone_id=zone_id, reason=reason, status=OrderStatus.CREATED, created_by=actor.user_ref,
                      created_at=ahora, updated_at=ahora, description=description)
        self._repository.create_order(order, self._evento("MaintenanceOrderCreated", order, reason=reason.value))
        return order

    def get_order(self, actor: Actor, order_id: str) -> Order:
        _exigir_rol(actor)
        return self._buscar(order_id)

    def list_orders(self, actor: Actor, status: OrderStatus | None = None, vehicle_id: str | None = None,
                    limit: int = 50, cursor: str | None = None) -> OrderPage:
        _exigir_rol(actor)
        return self._repository.list_orders(status, vehicle_id, limit, cursor)

    def withdraw(self, actor: Actor, order_id: str) -> Order:
        """El vehículo deja de estar disponible para los usuarios."""
        order = self._preparar(actor, order_id, OrderStatus.CREATED)
        nueva = replace(order, status=OrderStatus.WITHDRAWN, updated_at=self._clock.now())
        return self._guardar(order, nueva, "VehicleWithdrawnForMaintenance")

    def start_task(self, actor: Actor, order_id: str, kind: TaskKind, description: str | None = None) -> Order:
        """Crea la tarea de la orden ya empezada. Solo con el vehículo retirado."""
        order = self._preparar(actor, order_id, OrderStatus.WITHDRAWN)
        ahora = self._clock.now()
        task = Task(task_id=str(uuid.uuid4()), kind=kind, status=TaskStatus.IN_PROGRESS, started_by=actor.user_ref,
                    started_at=ahora, description=description)
        nueva = replace(order, status=OrderStatus.IN_PROGRESS, updated_at=ahora, task=task)
        return self._guardar(order, nueva, "MaintenanceTaskStarted", **_datos_tarea(task))

    def complete(self, actor: Actor, order_id: str) -> Order:
        """Termina la tarea: el vehículo queda listo para volver al servicio."""
        order = self._preparar(actor, order_id, OrderStatus.IN_PROGRESS)
        ahora = self._clock.now()
        task = replace(order.task, status=TaskStatus.COMPLETED, completed_at=ahora)
        nueva = replace(order, status=OrderStatus.COMPLETED, updated_at=ahora, task=task)
        return self._guardar(order, nueva, "MaintenanceCompleted", **_datos_tarea(task))

    def return_to_service(self, actor: Actor, order_id: str) -> Order:
        """El vehículo vuelve a estar disponible y la orden se cierra: admite una orden nueva."""
        order = self._preparar(actor, order_id, OrderStatus.COMPLETED)
        nueva = replace(order, status=OrderStatus.RETURNED, updated_at=self._clock.now())
        return self._guardar(order, nueva, "VehicleReturnedToService")

    def _preparar(self, actor: Actor, order_id: str, necesario: OrderStatus) -> Order:
        _exigir_rol(actor)
        order = self._buscar(order_id)
        if order.status is not necesario:
            raise InvalidTransition(order.status.value, necesario.value)
        return order

    def _guardar(self, anterior: Order, nueva: Order, event_type: str, **datos: Any) -> Order:
        self._repository.save_transition(nueva, anterior.status, self._evento(event_type, nueva, **datos))
        return nueva

    def _evento(self, event_type: str, order: Order, **datos: Any):
        # Sin las descripciones: son texto libre y el lake es inmutable.
        return new_event(event_type, SOURCE, {
            "order_id": order.order_id, "vehicle_id": order.vehicle_id, "vehicle_type": order.vehicle_type.value,
            "zone_id": order.zone_id, **datos}, ahora=order.updated_at)

    def _buscar(self, order_id: str) -> Order:
        order = self._repository.find_order(order_id)
        if order is None:
            raise OrderNotFound("la orden no existe")
        return order


def _datos_tarea(task: Task) -> dict[str, str]:
    return {"task_id": task.task_id, "task_kind": task.kind.value}


def _exigir_rol(actor: Actor) -> None:
    if actor.role not in ROLES:
        raise Forbidden("solo puede hacerlo el personal de mantenimiento")
