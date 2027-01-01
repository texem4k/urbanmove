"""Tabla transaccional en DynamoDB: escritura con `TransactWriteItems` (entidad + outbox) y lectura con
`GetItem` y `Query`."""
from __future__ import annotations

from typing import Any

from boto3.dynamodb.types import TypeSerializer

from urbanmove_shared.transactions import (ConditionCheck, Delete, Operation, Put, TransactionCanceled,
                                           Update, key_of)

_MAX_ITEMS = 100  # límite de DynamoDB por transacción
_tipos = TypeSerializer()


def _clave(pk: str, sk: str) -> dict[str, Any]:
    return {"PK": {"S": pk}, "SK": {"S": sk}}


def _condicion(existe: bool | None, expect: dict[str, Any]) -> dict[str, Any]:
    """Expresión de condición con nombres y valores parametrizados (nunca texto del usuario)."""
    partes, nombres, valores = [], {}, {}
    if existe is True:
        partes.append("attribute_exists(PK)")
    elif existe is False:
        partes.append("attribute_not_exists(PK)")
    for i, (atributo, valor) in enumerate(expect.items()):
        nombres[f"#c{i}"], valores[f":c{i}"] = atributo, _tipos.serialize(valor)
        partes.append(f"#c{i} = :c{i}")
    resultado: dict[str, Any] = {}
    if partes:
        resultado["ConditionExpression"] = " AND ".join(partes)
    if nombres:
        resultado["ExpressionAttributeNames"], resultado["ExpressionAttributeValues"] = nombres, valores
    return resultado


def _a_dynamodb(tabla: str, op: Operation) -> dict[str, Any]:
    if isinstance(op, Put):
        put = {"TableName": tabla, "Item": {k: _tipos.serialize(v) for k, v in op.item.items()}}
        put.update(_condicion(False if op.if_not_exists else None, {}))
        return {"Put": put}
    if isinstance(op, Update):
        if not op.set:
            raise ValueError("Update necesita al menos un atributo en `set`")
        cond = _condicion(True, op.expect)
        nombres, valores = cond.get("ExpressionAttributeNames", {}), cond.get("ExpressionAttributeValues", {})
        asignaciones = []
        for i, (atributo, valor) in enumerate(op.set.items()):
            nombres[f"#s{i}"], valores[f":s{i}"] = atributo, _tipos.serialize(valor)
            asignaciones.append(f"#s{i} = :s{i}")
        return {"Update": {"TableName": tabla, "Key": _clave(op.pk, op.sk),
                           "UpdateExpression": "SET " + ", ".join(asignaciones),
                           "ConditionExpression": cond["ConditionExpression"],
                           "ExpressionAttributeNames": nombres, "ExpressionAttributeValues": valores}}
    if isinstance(op, Delete):
        return {"Delete": {"TableName": tabla, "Key": _clave(op.pk, op.sk),
                           **_condicion(True if op.must_exist else None, op.expect)}}
    cond = _condicion(op.exists, op.expect)
    return {"ConditionCheck": {"TableName": tabla, "Key": _clave(op.pk, op.sk), **cond}}


def _simple(nombre: str, valor: dict[str, Any]) -> str | int:
    """Inverso de lo que escribe `transact_write`: texto (S) y enteros (N)."""
    if "S" in valor:
        return valor["S"]
    if "N" in valor:
        try:
            return int(valor["N"])
        except ValueError:
            raise ValueError(f"el atributo '{nombre}' no es un entero") from None
    raise ValueError(f"el atributo '{nombre}' no es texto ni número")


class DynamoTransactionalTable:
    def __init__(self, client, table_name: str) -> None:
        self._client = client  # cliente de bajo nivel: boto3.client("dynamodb")
        self._table = table_name

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        """El ítem, o None si no existe. Lectura consistente: ve siempre la última escritura.

        Devuelve los mismos valores simples que se escriben: `str` e `int`, nunca `Decimal`.
        Un atributo de otro tipo (lo habrá escrito otra herramienta) da ValueError.
        """
        respuesta = self._client.get_item(TableName=self._table, Key=_clave(pk, sk), ConsistentRead=True)
        item = respuesta.get("Item")
        return None if item is None else {nombre: _simple(nombre, valor) for nombre, valor in item.items()}

    def transact_write(self, ops: list[Operation]) -> None:
        if not ops:
            raise ValueError("una transacción necesita al menos una operación")
        if len(ops) > _MAX_ITEMS:
            raise ValueError("DynamoDB admite como máximo 100 operaciones por transacción")
        claves = [key_of(op) for op in ops]
        if len(set(claves)) != len(claves):
            raise ValueError("DynamoDB rechaza dos operaciones sobre el mismo ítem en una transacción")
        items = [_a_dynamodb(self._table, op) for op in ops]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException:
            raise TransactionCanceled("transacción cancelada") from None

    def query(self, key: tuple[str, str | int], sort_key: str, *, index: str | None = None,
              up_to: str | int | None = None, limit: int = 100, descending: bool = False) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit debe ser al menos 1")
        # Nombres siempre parametrizados: `status` y otros son palabras reservadas de DynamoDB.
        condicion = "#k = :k"
        nombres, valores = {"#k": key[0]}, {":k": _tipos.serialize(key[1])}
        if up_to is not None:
            condicion += " AND #r <= :r"
            nombres["#r"], valores[":r"] = sort_key, _tipos.serialize(up_to)
        consulta: dict[str, Any] = {"TableName": self._table, "KeyConditionExpression": condicion,
                                    "ExpressionAttributeNames": nombres, "ExpressionAttributeValues": valores,
                                    "ScanIndexForward": not descending}
        if index is None:
            consulta["ConsistentRead"] = True  # un índice global no la admite
        else:
            consulta["IndexName"] = index
        items: list[dict[str, Any]] = []
        # Sin filtros, `Limit` cuenta lo que se devuelve; pero una página corta también al llegar a 1 MB.
        while len(items) < limit:
            respuesta = self._client.query(**consulta, Limit=limit - len(items))
            items += [{nombre: _simple(nombre, v) for nombre, v in item.items()} for item in respuesta["Items"]]
            if "LastEvaluatedKey" not in respuesta:
                break
            consulta["ExclusiveStartKey"] = respuesta["LastEvaluatedKey"]
        return items
