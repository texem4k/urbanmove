"""Casos de uso de Mantenimiento. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any

from services.maintenance.domain.errors import (Forbidden, InvalidTransition, OrderNotFound, RepairNotAllowed,
                                                TaskChanged, VehicleNotFound, VehicleNotWithdrawable)
from services.maintenance.domain.model import (TASK_FOR, WITHDRAWABLE, Order, OrderPage, OrderReason, OrderStatus,
                                               Task, MaintenanceTask, TaskResult, TaskStatus, VehicleType)
from services.maintenance.ports import MaintenanceRepository, VehicleStateReader
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Actor, Clock

SOURCE = "maintenance"
ROLES = frozenset({"maintenance", "admin"})


class MaintenanceService:
    def __init__(self, repository: MaintenanceRepository, vehicles: VehicleStateReader, clock: Clock) -> None:
        self._repository = repository
        self._vehicles = vehicles
        self._clock = clock

    def create_order(self, actor: Actor, vehicle_id: str, vehicle_type: VehicleType, zone_id: str,
                     reason: OrderReason, description: str | None = None) -> Order:
        """Solo puede haber una orden abierta por vehículo: si ya la hay, lanza OrderAlreadyOpen."""
        _exigir_rol(actor)
        ahora = self._clock.now()
        order = Order(order_id=str(uuid.uuid4()), vehicle_id=vehicle_id, vehicle_type=vehicle_type,
                      zone_id=zone_id, reason=reason, status=OrderStatus.CREATED, created_by=actor.user_ref,
                      created_at=ahora, updated_at=ahora, description=description)
        self._repository.create_order(order, self._evento("MaintenanceOrderCreated", actor, order, reason=reason.value))
        return order

    def get_order(self, actor: Actor, order_id: str) -> Order:
        _exigir_rol(actor)
        return self._buscar(order_id)

    def list_orders(self, actor: Actor, status: OrderStatus | None = None, vehicle_id: str | None = None,
                    limit: int = 50, cursor: str | None = None) -> OrderPage:
        _exigir_rol(actor)
        return self._repository.list_orders(status, vehicle_id, limit, cursor)

    def withdraw(self, actor: Actor, order_id: str) -> Order:
        """El vehículo deja de estar disponible para los usuarios. Solo si está libre: ni reservado ni en uso.

        OJO: reduce los choques, no los elimina. Alguien puede reservarlo entre la consulta y la llegada del
        evento a Disponibilidad, que entonces lo rechaza (plan §4), y aquí la orden queda en WITHDRAWN.
        """
        order = self._preparar(actor, order_id, OrderStatus.CREATED)
        estado = self._vehicles.state_of(actor, order.vehicle_id)
        if estado is None:
            raise VehicleNotFound("el vehículo no existe")
        if estado not in WITHDRAWABLE:
            raise VehicleNotWithdrawable(f"el vehículo está en {estado.value} y no se puede retirar")
        nueva = replace(order, status=OrderStatus.WITHDRAWN, updated_at=self._clock.now(),
                        withdrawn_by=actor.user_ref)
        return self._guardar(actor, order, nueva, "VehicleWithdrawnForMaintenance")

    def start_task(self, actor: Actor, order_id: str, description: str | None = None) -> Order:
        """Crea la tarea ya empezada. El motivo de la orden decide cuál es."""
        order = self._preparar(actor, order_id, OrderStatus.WITHDRAWN)
        ahora = self._clock.now()
        task = _tarea_empezada(actor, order.reason, description, ahora)
        nueva = replace(order, status=OrderStatus.IN_PROGRESS, updated_at=ahora, task=task)
        return self._guardar(actor, order, nueva, "MaintenanceTaskStarted", **_datos_tarea(task))

    def switch_to_repair(self, actor: Actor, order_id: str, description: str | None = None) -> Order:
        """Al verificar una recarga o una revisión ha aparecido una avería: cierra la orden y abre otra, con la
        reparación ya empezada. Devuelve la nueva.

        Sin `description`, hereda las notas de la verificación, que cuentan qué falló.
        """
        order = self._preparar(actor, order_id, OrderStatus.IN_PROGRESS)
        if order.task.kind is MaintenanceTask.REPAIR:
            raise RepairNotAllowed("la tarea ya es una reparación")
        if order.task.result is not TaskResult.FAILED:
            raise RepairNotAllowed("antes hay que verificar el vehículo y que falle")
        return self._sustituir(actor, order, OrderReason.BREAKDOWN, description or order.task.notes)

    def complete(self, actor: Actor, order_id: str, task_id: str, result: TaskResult,
                 notes: str | None = None) -> Order:
        """Anota la verificación del vehículo. Con OK queda listo para volver al servicio; con FAILED, la tarea
        sigue en curso y no se emite evento, porque el vehículo no cambia de estado.

        Pide `task_id` para no dar por buena una tarea distinta de la que se ha comprobado.
        """
        order = self._preparar(actor, order_id, OrderStatus.IN_PROGRESS)
        if order.task.task_id != task_id:
            raise TaskChanged("esa no es la tarea de la orden; vuelve a consultarla")
        ahora = self._clock.now()
        task = replace(order.task, result=result, verified_by=actor.user_ref, notes=notes)
        if result is TaskResult.FAILED:
            nueva = replace(order, updated_at=ahora, task=task)
            self._repository.save_transition(nueva, order)
            return nueva
        task = replace(task, status=TaskStatus.COMPLETED, completed_at=ahora)
        nueva = replace(order, status=OrderStatus.COMPLETED, updated_at=ahora, completed_by=actor.user_ref, task=task)
        origen = _datos_origen(self._buscar(order.previous_order_id)) if order.previous_order_id else {}
        return self._guardar(actor, order, nueva, "MaintenanceCompleted", reason=order.reason.value,
                             **_datos_tarea(task), **origen)

    def return_to_service(self, actor: Actor, order_id: str, zone_id: str | None = None) -> Order:
        """El vehículo vuelve a estar disponible y la orden se cierra: admite una orden nueva.

        `zone_id`: dónde se deja, si no es la zona de la orden.
        """
        order = self._preparar(actor, order_id, OrderStatus.COMPLETED)
        nueva = replace(order, status=OrderStatus.RETURNED, updated_at=self._clock.now(),
                        returned_by=actor.user_ref, zone_id=zone_id or order.zone_id)
        return self._guardar(actor, order, nueva, "VehicleReturnedToService")

    def _sustituir(self, actor: Actor, order: Order, reason: OrderReason, description: str | None) -> Order:
        """Cierra la orden sin terminar y abre otra para el mismo vehículo, que ya está retirado.

        No emite MaintenanceCompleted ni VehicleReturnedToService: harían pasar el vehículo por READY_FOR_SERVICE o
        AVAILABLE, y Disponibilidad solo admite otra tarea desde CHARGING o REPAIRING (plan §4).
        """
        ahora = self._clock.now()
        nueva = Order(order_id=str(uuid.uuid4()), vehicle_id=order.vehicle_id, vehicle_type=order.vehicle_type,
                      zone_id=order.zone_id, reason=reason, status=OrderStatus.IN_PROGRESS,
                      created_by=actor.user_ref, created_at=ahora, updated_at=ahora, description=description,
                      task=_tarea_empezada(actor, reason, description, ahora), withdrawn_by=order.withdrawn_by,
                      previous_order_id=order.order_id)
        cerrada = replace(order, status=OrderStatus.REPLACED, updated_at=ahora, next_order_id=nueva.order_id,
                          task=replace(order.task, status=TaskStatus.CANCELLED))
        self._repository.replace_order(cerrada, order, nueva, [
            self._evento("MaintenanceOrderCreated", actor, nueva, reason=reason.value, **_datos_origen(order)),
            self._evento("MaintenanceTaskStarted", actor, nueva, **_datos_tarea(nueva.task))])
        return nueva

    def _preparar(self, actor: Actor, order_id: str, necesario: OrderStatus) -> Order:
        _exigir_rol(actor)
        order = self._buscar(order_id)
        if order.status is not necesario:
            raise InvalidTransition(order.status.value, necesario.value)
        return order

    def _guardar(self, actor: Actor, anterior: Order, nueva: Order, event_type: str, **datos: Any) -> Order:
        self._repository.save_transition(nueva, anterior, self._evento(event_type, actor, nueva, **datos))
        return nueva

    def _evento(self, event_type: str, actor: Actor, order: Order, **datos: Any):
        # Sin las descripciones ni las notas: son texto libre y el lake es inmutable.
        return new_event(event_type, SOURCE, {
            "order_id": order.order_id, "vehicle_id": order.vehicle_id, "vehicle_type": order.vehicle_type.value,
            "zone_id": order.zone_id, "user_ref": actor.user_ref, **datos}, ahora=order.updated_at)

    def _buscar(self, order_id: str) -> Order:
        order = self._repository.find_order(order_id)
        if order is None:
            raise OrderNotFound("la orden no existe")
        return order


def _tarea_empezada(actor: Actor, reason: OrderReason, description: str | None, ahora: datetime) -> Task:
    return Task(task_id=str(uuid.uuid4()), kind=TASK_FOR[reason], status=TaskStatus.IN_PROGRESS,
                started_by=actor.user_ref, started_at=ahora, description=description)


def _datos_origen(anterior: Order) -> dict[str, str]:
    """La orden sustituida y su motivo: sin él, Telemetría no sabría que el vehículo entró, p. ej., por una revisión."""
    return {"previous_order_id": anterior.order_id, "previous_reason": anterior.reason.value}


def _datos_tarea(task: Task) -> dict[str, str]:
    return {"task_id": task.task_id, "task_type": task.kind.value}


def _exigir_rol(actor: Actor) -> None:
    if actor.role not in ROLES:
        raise Forbidden("solo puede hacerlo el personal de mantenimiento")
