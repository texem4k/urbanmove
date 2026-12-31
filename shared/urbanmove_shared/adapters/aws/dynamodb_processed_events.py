"""ProcessedEvents en DynamoDB: un alquiler por `event_id` con escritura condicional.

Ítem `PROCESSED#<event_id>`: `status` = IN_PROGRESS (con `lease_until`) o DONE. `try_start` solo
escribe si no existe o si su alquiler caducó, así que dos procesos nunca lo toman a la vez.
"""
from __future__ import annotations

from datetime import timedelta

from urbanmove_shared.ports import Clock

_PREFIJO = "PROCESSED#"
LEASE_SEGUNDOS_DEFECTO = 300


class DynamoProcessedEvents:
    def __init__(self, client, table_name: str, clock: Clock, lease_segundos: int = LEASE_SEGUNDOS_DEFECTO,
                 ttl_dias: int = 7) -> None:
        self._client, self._table, self._clock = client, table_name, clock
        self._lease = timedelta(seconds=lease_segundos)
        self._ttl = timedelta(days=ttl_dias)

    @staticmethod
    def _key(event_id: str) -> dict:
        return {"PK": {"S": _PREFIJO + event_id}, "SK": {"S": "EVENT"}}

    def try_start(self, event_id: str) -> bool:
        ahora = self._clock.now()
        try:
            self._client.put_item(
                TableName=self._table,
                Item={**self._key(event_id), "status": {"S": "IN_PROGRESS"},
                      "lease_until": {"N": str(int((ahora + self._lease).timestamp()))},
                      "ttl": {"N": str(int((ahora + self._ttl).timestamp()))}},
                ConditionExpression="attribute_not_exists(PK) OR (#s = :en_curso AND lease_until < :ahora)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":en_curso": {"S": "IN_PROGRESS"},
                                           ":ahora": {"N": str(int(ahora.timestamp()))}},
            )
            return True
        except self._client.exceptions.ConditionalCheckFailedException:
            return False

    def is_done(self, event_id: str) -> bool:
        item = self._client.get_item(TableName=self._table, Key=self._key(event_id), ConsistentRead=True).get("Item")
        return item is not None and item["status"]["S"] == "DONE"

    def complete(self, event_id: str) -> None:
        self._client.update_item(
            TableName=self._table, Key=self._key(event_id),
            UpdateExpression="SET #s = :hecho REMOVE lease_until",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":hecho": {"S": "DONE"}})

    def release(self, event_id: str) -> None:
        self._client.delete_item(
            TableName=self._table, Key=self._key(event_id),
            ConditionExpression="#s = :en_curso",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":en_curso": {"S": "IN_PROGRESS"}})
