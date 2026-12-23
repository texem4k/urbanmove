"""Lo común a los repositorios en memoria y en DynamoDB: los ítems y las escrituras.

Los dos guardan los mismos ítems con las mismas operaciones de `shared/`; solo cambia cómo listan.

| PK                  | SK    | Qué es                                                     |
| ORDER#<order_id>    | META  | La orden, con su tarea en los atributos `task_*`           |
| LOCK#<vehicle_id>   | LOCK  | Cerrojo: existe mientras el vehículo tenga una orden abierta |

Solo las órdenes llevan `entity` y `list_key`, que son las claves de los listados.
"""
from __future__ import annotations

from datetime import datetime

from services.maintenance.domain.errors import ConcurrentUpdate, OrderAlreadyOpen
from services.maintenance.domain.model import (Order, OrderPage, OrderReason, OrderStatus, Task, TaskKind,
                                               TaskStatus, VehicleType, cursor_of)
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN
from urbanmove_shared.transactions import Delete, Put, TransactionalTable, TransactionCanceled, Update

ENTITY = "ORDER"
_INMUTABLES = ("PK", "SK", "entity", "list_key", "order_id", "vehicle_id", "vehicle_type", "zone_id", "reason",
               "created_by", "created_at", "description")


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

    def save_transition(self, order: Order, previous: OrderStatus, event: Envelope) -> None:
        cambios = {k: v for k, v in order_item(order).items() if k not in _INMUTABLES}
        ops = [Update(f"ORDER#{order.order_id}", "META", cambios, expect={"status": previous.value})]
        if order.status is OrderStatus.RETURNED:
            ops.append(Delete(f"LOCK#{order.vehicle_id}", "LOCK", must_exist=True, expect={"order_id": order.order_id}))
        try:
            transact_with_event(self._tx, ops, TOPIC_DOMAIN, event, order.updated_at)
        except TransactionCanceled:
            raise ConcurrentUpdate("la orden cambió mientras se procesaba la petición; repítela") from None

    def find_order(self, order_id: str) -> Order | None:
        item = self._tx.get(f"ORDER#{order_id}", "META")
        return to_order(item) if item else None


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
            "updated_at": order.updated_at.isoformat(), "description": order.description}
    task = order.task
    if task is not None:
        item |= {"task_id": task.task_id, "task_kind": task.kind.value, "task_status": task.status.value,
                 "task_started_by": task.started_by, "task_started_at": task.started_at.isoformat(),
                 "task_completed_at": task.completed_at.isoformat() if task.completed_at else None,
                 "task_description": task.description}
    return {k: v for k, v in item.items() if v is not None}


def to_order(item: dict[str, str]) -> Order:
    task = None
    if "task_id" in item:
        completed_at = item.get("task_completed_at")
        task = Task(task_id=item["task_id"], kind=TaskKind(item["task_kind"]), status=TaskStatus(item["task_status"]),
                    started_by=item["task_started_by"], started_at=datetime.fromisoformat(item["task_started_at"]),
                    completed_at=datetime.fromisoformat(completed_at) if completed_at else None,
                    description=item.get("task_description"))
    return Order(
        order_id=item["order_id"], vehicle_id=item["vehicle_id"], vehicle_type=VehicleType(item["vehicle_type"]),
        zone_id=item["zone_id"], reason=OrderReason(item["reason"]), status=OrderStatus(item["status"]),
        created_by=item["created_by"], created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]), description=item.get("description"), task=task)
