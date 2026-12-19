"""Tabla transaccional en memoria: simula `TransactWriteItems` y el stream de DynamoDB.

`transact_write` aplica todas las operaciones o ninguna, igual que DynamoDB: si una condición
falla se lanza `TransactionCanceled` y no se escribe nada (tampoco el outbox).
Cada escritura genera un registro en `stream` con el formato de Streams (INSERT/MODIFY/REMOVE).
"""
from __future__ import annotations

from typing import Any

from urbanmove_shared.outbox import type_item
from urbanmove_shared.transactions import (ConditionCheck, Delete, Operation, Put, TransactionCanceled,
                                           Update, key_of)


class InMemoryTransactionalTable:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.stream: list[dict[str, Any]] = []
        self._seq = 0

    @staticmethod
    def _cumple(actual: dict[str, Any] | None, existe: bool | None, expect: dict[str, Any]) -> bool:
        if existe is True and actual is None:
            return False
        if existe is False and actual is not None:
            return False
        return all(actual is not None and actual.get(k) == v for k, v in expect.items())

    def _comprobar(self, op: Operation) -> None:
        actual = self.items.get(key_of(op))
        if isinstance(op, Put):
            ok = self._cumple(actual, False if op.if_not_exists else None, {})
        elif isinstance(op, Update):
            ok = self._cumple(actual, True, op.expect)
        elif isinstance(op, Delete):
            ok = self._cumple(actual, True if op.must_exist else None, op.expect)
        else:
            ok = self._cumple(actual, op.exists, op.expect)
        if not ok:
            raise TransactionCanceled("condición no cumplida")

    def _registrar(self, evento: str, imagen: dict[str, Any] | None) -> None:
        self._seq += 1
        dynamodb: dict[str, Any] = {"SequenceNumber": f"{self._seq:021d}"}
        if imagen is not None:
            dynamodb["NewImage"] = type_item(imagen)
        self.stream.append({"eventName": evento, "dynamodb": dynamodb})

    def transact_write(self, ops: list[Operation]) -> None:
        if not ops:
            raise ValueError("una transacción necesita al menos una operación")
        claves = [key_of(op) for op in ops]
        if len(set(claves)) != len(claves):
            raise ValueError("DynamoDB rechaza dos operaciones sobre el mismo ítem en una transacción")
        for op in ops:  # primero se valida todo contra el estado previo...
            self._comprobar(op)
        for op, clave in zip(ops, claves):  # ...y solo entonces se aplica
            if isinstance(op, Put):
                evento = "MODIFY" if clave in self.items else "INSERT"
                self.items[clave] = dict(op.item)
                self._registrar(evento, op.item)
            elif isinstance(op, Update):
                self.items[clave] = {**self.items[clave], **op.set}
                self._registrar("MODIFY", self.items[clave])
            elif isinstance(op, Delete) and clave in self.items:
                del self.items[clave]
                self._registrar("REMOVE", None)

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        return self.items.get((pk, sk))
