"""Lo común a los repositorios en memoria y en DynamoDB: los ítems y las escrituras.

Los dos guardan los mismos ítems con las mismas operaciones de `shared/`; solo cambia cómo listan.

| PK                  | SK    | Qué es                                                     |
| ORDER#<order_id>    | META  | La orden, con `task` y `notices` como texto JSON           |
| LOCK#<vehicle_id>   | LOCK  | Cerrojo: existe mientras el vehículo tenga una orden abierta |

Solo las órdenes llevan `entity` y `list_key`, que son las claves de los listados.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime

from services.maintenance.domain.errors import ConcurrentUpdate, OrderAlreadyOpen
from services.maintenance.domain.model import (Notice, Order, OrderPage, OrderReason, OrderStatus, Task, MaintenanceTask,
                                               TaskResult, TaskStatus, VehicleType, cursor_of)
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import build_outbox_item, transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN
from urbanmove_shared.transactions import Delete, Operation, Put, TransactionalTable, TransactionCanceled, Update

ENTITY = "ORDER"
_INMUTABLES = ("PK", "SK", "entity", "list_key", "order_id", "vehicle_id", "vehicle_type", "reason",
               "created_by", "created_at", "description", "previous_order_id")


class TableRepository:
    def __init__(self, table: TransactionalTable) -> None:
        self._tx = table


    def create_order(self, order: Order, event: Envelope) -> None:
        lock = {"PK": f"LOCK#{order.vehicle_id}", "SK": "LOCK", "order_id": order.order_id}
        try:
            transact_with_event(self._tx, [Put(order_item(order), if_not_exists=True),
                                              Put(lock, if_not_exists=True)], TOPIC_DOMAIN, event, order.created_at)
        except TransactionCanceled:
            # También se cancela por un choque pasajero: el cerrojo dice cuál de los dos casos es.
            existente = self._tx.get(lock["PK"], lock["SK"])
            if existente is None:
                raise ConcurrentUpdate("otra petición se cruzó con esta; repítela") from None
            raise OrderAlreadyOpen(existente["order_id"]) from None

    def save_transition(self, order: Order, previous: Order, event: Envelope | None = None) -> None:
        ops: list[Operation] = [_update_order(order, previous)]
        if order.status is OrderStatus.RETURNED:
            ops.append(Delete(f"LOCK#{order.vehicle_id}", "LOCK", must_exist=True, expect={"order_id": order.order_id}))
        self._aplicar(ops, [event] if event else [], order.updated_at)

    def replace_order(self, closed: Order, previous: Order, replacement: Order, events: list[Envelope]) -> None:
        self._aplicar([
            _update_order(closed, previous),
            Put(order_item(replacement), if_not_exists=True),
            Update(f"LOCK#{closed.vehicle_id}", "LOCK", {"order_id": replacement.order_id},
                   expect={"order_id": closed.order_id})], events, closed.updated_at)

    def _aplicar(self, ops: list[Operation], events: list[Envelope], ahora: datetime) -> None:
        """Las operaciones y sus eventos, en una sola transacción."""
        eventos = [Put(build_outbox_item(TOPIC_DOMAIN, event, ahora)) for event in events]
        try:
            self._tx.transact_write([*ops, *eventos])
        except TransactionCanceled:
            raise ConcurrentUpdate("la orden cambió mientras se procesaba la petición; consúltala antes de repetirla") from None

    def find_order(self, order_id: str) -> Order | None:
        item = self._tx.get(f"ORDER#{order_id}", "META")
        return to_order(item) if item else None


def _update_order(order: Order, previous: Order) -> Update:
    """Guarda los cambios de la orden solo si nadie la ha cambiado desde `previous`."""
    cambios = {k: v for k, v in order_item(order).items() if k not in _INMUTABLES}
    # También la tarea y los avisos: una verificación fallida o un aviso nuevo no cambian el estado.
    esperado = {"status": previous.status.value, "notices": _notices_json(previous.notices)}
    if previous.task is not None:
        esperado["task"] = _task_json(previous.task)
    return Update(f"ORDER#{order.order_id}", "META", cambios, expect=esperado)


def page_of(orders: list[Order], limit: int) -> OrderPage:
    """`orders` debe traer al menos una orden más que `limit` si las hay: así se sabe si quedan páginas."""
    pagina = orders[:limit]
    return OrderPage(pagina, cursor_of(pagina[-1]) if len(orders) > limit else None)


def order_item(order: Order) -> dict[str, str]:
    """Todo como texto, que es lo que admiten las tablas; los campos vacíos no se guardan."""
    item = {"PK": f"ORDER#{order.order_id}", "SK": "META", "entity": ENTITY, "list_key": cursor_of(order),
            "order_id": order.order_id, "vehicle_id": order.vehicle_id, "vehicle_type": order.vehicle_type.value,
            "zone_id": order.zone_id, "reason": order.reason.value, "status": order.status.value,
            "created_by": order.created_by, "created_at": order.created_at.isoformat(),
            "updated_at": order.updated_at.isoformat(), "description": order.description,
            "task": _task_json(order.task) if order.task else None, "withdrawn_by": order.withdrawn_by,
            "completed_by": order.completed_by, "returned_by": order.returned_by,
            "previous_order_id": order.previous_order_id, "next_order_id": order.next_order_id,
            "notices": _notices_json(order.notices)}
    return {k: v for k, v in item.items() if v is not None}


def to_order(item: dict[str, str]) -> Order:
    return Order(
        order_id=item["order_id"], vehicle_id=item["vehicle_id"], vehicle_type=VehicleType(item["vehicle_type"]),
        zone_id=item["zone_id"], reason=OrderReason(item["reason"]), status=OrderStatus(item["status"]),
        created_by=item["created_by"], created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]), description=item.get("description"),
        task=_to_task(item["task"]) if "task" in item else None, withdrawn_by=item.get("withdrawn_by"),
        completed_by=item.get("completed_by"), returned_by=item.get("returned_by"),
        previous_order_id=item.get("previous_order_id"), next_order_id=item.get("next_order_id"),
        notices=tuple(Notice(OrderReason(n["reason"]), datetime.fromisoformat(n["detected_at"]), n["description"])
                      for n in json.loads(item["notices"])))


def _task_json(task: Task) -> str:
    """En un solo atributo, para que al guardarla no queden datos de la anterior. La misma tarea da siempre
    el mismo texto."""
    return json.dumps(asdict(task), default=datetime.isoformat, ensure_ascii=False)


def _notices_json(notices: tuple[Notice, ...]) -> str:
    """Se guarda también sin avisos ("[]"): así se detecta el primero que llegue a la vez que otro cambio."""
    return json.dumps([asdict(notice) for notice in notices], default=datetime.isoformat, ensure_ascii=False)


def _to_task(texto: str) -> Task:
    datos = json.loads(texto)
    completed_at, result = datos["completed_at"], datos["result"]
    return Task(**datos | {
        "kind": MaintenanceTask(datos["kind"]), "status": TaskStatus(datos["status"]),
        "started_at": datetime.fromisoformat(datos["started_at"]),
        "completed_at": datetime.fromisoformat(completed_at) if completed_at else None,
        "result": TaskResult(result) if result else None})
