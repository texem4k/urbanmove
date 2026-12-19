"""Casos de uso de Mantenimiento. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid

from services.maintenance.domain.errors import Forbidden, OrderNotEditable, OrderNotFound
from services.maintenance.domain.model import (ADMITEN_TAREAS, Order, OrderPage, OrderReason, OrderStatus, Task,
                                               TaskKind, TaskStatus, VehicleType)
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
        # `description` no va en el evento: es texto libre y el lake es inmutable.
        event = new_event("MaintenanceOrderCreated", SOURCE, {
            "order_id": order.order_id, "vehicle_id": vehicle_id, "vehicle_type": vehicle_type.value,
            "zone_id": zone_id, "reason": reason.value}, ahora=ahora)
        self._repository.create_order(order, event)
        return order

    def get_order(self, actor: Actor, order_id: str) -> Order:
        _exigir_rol(actor)
        return self._buscar(order_id)

    def list_orders(self, actor: Actor, status: OrderStatus | None = None, vehicle_id: str | None = None,
                    limit: int = 50, cursor: str | None = None) -> OrderPage:
        _exigir_rol(actor)
        return self._repository.list_orders(status, vehicle_id, limit, cursor)

    def add_task(self, actor: Actor, order_id: str, kind: TaskKind, description: str | None = None) -> Task:
        """Apunta una tarea pendiente. Empezarla será otra operación, que exigirá el vehículo retirado."""
        _exigir_rol(actor)
        order = self._buscar(order_id)
        if order.status not in ADMITEN_TAREAS:
            raise OrderNotEditable("la orden ya está terminada y no admite más tareas")
        task = Task(task_id=str(uuid.uuid4()), order_id=order_id, kind=kind, status=TaskStatus.PENDING,
                    created_by=actor.user_ref, created_at=self._clock.now(), description=description)
        self._repository.add_task(order, task)
        return task

    def list_tasks(self, actor: Actor, order_id: str) -> list[Task]:
        _exigir_rol(actor)
        self._buscar(order_id)  # una orden sin tareas no es lo mismo que una orden que no existe
        return self._repository.list_tasks(order_id)

    def _buscar(self, order_id: str) -> Order:
        order = self._repository.find_order(order_id)
        if order is None:
            raise OrderNotFound("la orden no existe")
        return order


def _exigir_rol(actor: Actor) -> None:
    if actor.role not in ROLES:
        raise Forbidden("solo puede hacerlo el personal de mantenimiento")
