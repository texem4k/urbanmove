"""Casos de uso de Mantenimiento. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any

from services.maintenance.domain.errors import (ConcurrentUpdate, Forbidden, InvalidTransition, OrderAlreadyOpen,
                                                OrderNotFound, RepairNotAllowed, TaskChanged, VehicleNotFound,
                                                VehicleNotWithdrawable)
from services.maintenance.domain.model import (CLOSED, PRIORITY, TASK_FOR, WITHDRAWABLE, Notice, Order, OrderPage,
                                               OrderReason, OrderStatus, Task, MaintenanceTask, TaskResult,
                                               TaskStatus, VehicleType)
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
                     reason: OrderReason, description: str | None = None,
                     detected_at: datetime | None = None) -> tuple[Order, bool]:
        """Abre una orden. Devuelve la orden y si es nueva.

        Solo puede haber una abierta por vehículo: si ya la hay, deja esta anotada en ella (`Notice`), para abrirla al
        acabar la primera, y devuelve la que está abierta. Lanza OrderAlreadyOpen si no aporta nada (`_aporta_algo`).

        `detected_at`: cuándo se detectó el problema, si no es ahora. Solo se usa si ya hay una orden abierta.
        """
        _exigir_rol(actor)
        ahora = self._clock.now()
        order = Order(order_id=str(uuid.uuid4()), vehicle_id=vehicle_id, vehicle_type=vehicle_type,
                      zone_id=zone_id, reason=reason, status=OrderStatus.CREATED, created_by=actor.user_ref,
                      created_at=ahora, updated_at=ahora, description=description)
        try:
            self._repository.create_order(
                order, self._evento("MaintenanceOrderCreated", actor, order, reason=reason.value))
        except OrderAlreadyOpen as exc:
            return self._anotar(self._buscar(exc.order_id), Notice(reason, detected_at or ahora, description)), False
        return order, True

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

        Sin `description`, hereda las notas de la verificación, que cuentan qué falló. Si había una avería avisada,
        se da por atendida con esta reparación.
        """
        order = self._preparar(actor, order_id, OrderStatus.IN_PROGRESS)
        if order.task.kind is MaintenanceTask.REPAIR:
            raise RepairNotAllowed("la tarea ya es una reparación")
        if order.task.result is not TaskResult.FAILED:
            raise RepairNotAllowed("antes hay que verificar el vehículo y que falle")
        cerrada = replace(order, task=replace(order.task, status=TaskStatus.CANCELLED))
        return self._sustituir(actor, order, cerrada, OrderReason.BREAKDOWN, description or order.task.notes)[1]

    def complete(self, actor: Actor, order_id: str, task_id: str, result: TaskResult,
                 notes: str | None = None) -> Order:
        """Anota la verificación del vehículo. Con OK queda listo para volver al servicio, salvo que haya avisos
        pendientes: entonces la orden se cierra (REPLACED) y empieza la del aviso más urgente. Con FAILED, la tarea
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
        if order.notices:
            return self._sustituir(actor, order, nueva, _mas_urgente(order.notices))[0]
        # Si la anterior se devolvió al servicio, ya emitió su propio MaintenanceCompleted.
        anterior = self._buscar(order.previous_order_id) if order.previous_order_id else None
        origen = _datos_origen(anterior) if anterior and anterior.status is OrderStatus.REPLACED else {}
        return self._guardar(actor, order, nueva, "MaintenanceCompleted", reason=order.reason.value,
                             **_datos_tarea(task), **origen)

    def return_to_service(self, actor: Actor, order_id: str, zone_id: str | None = None) -> Order:
        """El vehículo vuelve a estar disponible y la orden se cierra: admite una orden nueva.

        Si llegó algún aviso después de completarla, la orden nueva se abre aquí. Está en CREATED: Disponibilidad no
        admite otra tarea desde READY_FOR_SERVICE, así que el vehículo hay que volver a retirarlo.

        `zone_id`: dónde se deja, si no es la zona de la orden.
        """
        order = self._preparar(actor, order_id, OrderStatus.COMPLETED)
        ahora = self._clock.now()
        devuelta = replace(order, status=OrderStatus.RETURNED, updated_at=ahora, returned_by=actor.user_ref,
                           zone_id=zone_id or order.zone_id)
        if not order.notices:
            return self._guardar(actor, order, devuelta, "VehicleReturnedToService")
        siguiente = _orden_siguiente(actor, devuelta, _mas_urgente(order.notices), None, ahora)
        devuelta = replace(devuelta, next_order_id=siguiente.order_id)
        self._repository.replace_order(devuelta, order, siguiente, [
            self._evento("VehicleReturnedToService", actor, devuelta),
            self._evento("MaintenanceOrderCreated", actor, siguiente, reason=siguiente.reason.value)])
        return devuelta

    def _anotar(self, order: Order, notice: Notice) -> Order:
        if order.status in CLOSED:
            raise ConcurrentUpdate("la orden abierta se cerró a la vez que llegaba esta petición; repítela")
        if not _aporta_algo(order, notice):
            raise OrderAlreadyOpen(order.order_id)
        nueva = replace(order, updated_at=self._clock.now(), notices=(*order.notices, notice))
        self._repository.save_transition(nueva, order)
        return nueva

    def _sustituir(self, actor: Actor, order: Order, cerrada: Order, reason: OrderReason,
                   description: str | None = None) -> tuple[Order, Order]:
        """Cierra la orden y abre otra para el mismo vehículo, que ya está retirado, con la tarea empezada. Devuelve
        las dos. `cerrada` es `order` con su tarea ya terminada o cancelada.

        No emite MaintenanceCompleted ni VehicleReturnedToService: harían pasar el vehículo por READY_FOR_SERVICE o
        AVAILABLE, y Disponibilidad solo admite otra tarea desde CHARGING o REPAIRING (plan §4).
        """
        ahora = self._clock.now()
        nueva = _orden_siguiente(actor, order, reason, description, ahora)
        nueva = replace(nueva, status=OrderStatus.IN_PROGRESS, withdrawn_by=order.withdrawn_by,
                        task=_tarea_empezada(actor, reason, nueva.description, ahora))
        cerrada = replace(cerrada, status=OrderStatus.REPLACED, updated_at=ahora, next_order_id=nueva.order_id)
        self._repository.replace_order(cerrada, order, nueva, [
            self._evento("MaintenanceOrderCreated", actor, nueva, reason=reason.value, **_datos_origen(order)),
            self._evento("MaintenanceTaskStarted", actor, nueva, **_datos_tarea(nueva.task))])
        return cerrada, nueva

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


def _aporta_algo(order: Order, notice: Notice) -> bool:
    """Falso si el aviso ya está anotado o es el motivo de la propia orden. Con la tarea terminada, el mismo motivo
    solo cuenta si se detectó después: si no, es un aviso de antes que ha llegado tarde."""
    if any(anotado.reason is notice.reason for anotado in order.notices):
        return False
    if order.reason is not notice.reason:
        return True
    return order.status is OrderStatus.COMPLETED and notice.detected_at > order.task.completed_at


def _mas_urgente(notices: tuple[Notice, ...]) -> OrderReason:
    return min((notice.reason for notice in notices), key=PRIORITY.index)


def _orden_siguiente(actor: Actor, anterior: Order, reason: OrderReason, description: str | None,
                     ahora: datetime) -> Order:
    """Otra orden para el mismo vehículo. Atiende el aviso de `reason`, si lo hay, y hereda los demás."""
    avisos = {notice.reason: notice for notice in anterior.notices}
    atendido = avisos.pop(reason, None)
    return Order(order_id=str(uuid.uuid4()), vehicle_id=anterior.vehicle_id, vehicle_type=anterior.vehicle_type,
                 zone_id=anterior.zone_id, reason=reason, status=OrderStatus.CREATED, created_by=actor.user_ref,
                 created_at=ahora, updated_at=ahora, description=description or (atendido and atendido.description),
                 previous_order_id=anterior.order_id, notices=tuple(avisos.values()))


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
