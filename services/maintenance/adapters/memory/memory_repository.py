"""MaintenanceRepository en memoria, para tests y desarrollo sin AWS."""
from __future__ import annotations

from services.maintenance.adapters.table_repository import ENTITY, TableRepository, page_of, to_order
from services.maintenance.domain.model import OrderPage, OrderStatus
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable


class InMemoryMaintenanceRepository(TableRepository):
    """Para que se publiquen los eventos, la tabla debe tener `publisher` (como la de `build_transactional_table`)."""

    def __init__(self, table: InMemoryTransactionalTable) -> None:
        super().__init__(table)
        self._memory = table

    def list_orders(self, status: OrderStatus | None, vehicle_id: str | None, limit: int,
                    cursor: str | None) -> OrderPage:
        items = [i for i in self._memory.scan()
                 if i.get("entity") == ENTITY
                 and (status is None or i["status"] == status.value)
                 and (vehicle_id is None or i["vehicle_id"] == vehicle_id)
                 and (cursor is None or i["list_key"] < cursor)]
        items.sort(key=lambda i: i["list_key"], reverse=True)
        return page_of([to_order(i) for i in items], limit)
