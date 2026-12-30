"""MaintenanceRepository en DynamoDB. Los ítems y las escrituras están en `table_repository.py`.

Solo las órdenes llevan `entity` y `list_key`, así que los dos índices no contienen nada más.
"""
from __future__ import annotations

from typing import Any

from services.maintenance.adapters.table_repository import ENTITY, TableRepository, page_of, to_order
from services.maintenance.domain.model import Order, OrderPage, OrderStatus
from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable

INDEX_ALL = "orders-by-date"         # entity (HASH), list_key (RANGE)
INDEX_VEHICLE = "orders-by-vehicle"  # vehicle_id (HASH), list_key (RANGE)
_LEIDOS_POR_CONSULTA = 100


class DynamoMaintenanceRepository(TableRepository):
    def __init__(self, client, table_name: str) -> None:
        super().__init__(DynamoTransactionalTable(client, table_name))
        self._client = client
        self._table = table_name

    def list_orders(self, status: OrderStatus | None, vehicle_id: str | None, limit: int,
                    cursor: str | None) -> OrderPage:
        index, key, value = ((INDEX_ALL, "entity", ENTITY) if vehicle_id is None
                             else (INDEX_VEHICLE, "vehicle_id", vehicle_id))
        condicion = "#k = :k"
        nombres, valores = {"#k": key}, {":k": {"S": value}}
        if cursor is not None:
            condicion += " AND list_key < :c"
            valores[":c"] = {"S": cursor}
        consulta: dict[str, Any] = {
            "TableName": self._table, "IndexName": index, "ScanIndexForward": False,
            "Limit": _LEIDOS_POR_CONSULTA, "KeyConditionExpression": condicion,
            "ExpressionAttributeNames": nombres, "ExpressionAttributeValues": valores}
        if status is not None:
            consulta["FilterExpression"] = "#s = :s"
            nombres["#s"], valores[":s"] = "status", {"S": status.value}
        orders: list[Order] = []
        # DynamoDB filtra después de leer, así que una consulta puede volver casi vacía sin ser la última.
        # Se busca una orden de más para saber si hay otra página.
        while len(orders) <= limit:
            resp = self._client.query(**consulta)
            orders += [to_order(_plain(item)) for item in resp["Items"]]
            if "LastEvaluatedKey" not in resp:
                break
            consulta["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return page_of(orders, limit)


def _plain(item: dict[str, dict[str, str]]) -> dict[str, str]:
    """Las órdenes y los cerrojos solo guardan textos."""
    return {k: v["S"] for k, v in item.items()}
