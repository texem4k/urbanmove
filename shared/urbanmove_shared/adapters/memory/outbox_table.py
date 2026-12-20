"""Tabla transaccional en memoria: simula `TransactWriteItems` y el stream de DynamoDB.

`transact_write` aplica todas las operaciones o ninguna, igual que DynamoDB: si una condición
falla se lanza `TransactionCanceled` y no se escribe nada (tampoco el outbox).
Cada escritura genera un registro en `stream` con el formato de Streams (INSERT/MODIFY/REMOVE).
Es segura con varios hilos (FastAPI atiende los endpoints síncronos en varios).
"""
from __future__ import annotations

from threading import Lock
from typing import Any

from urbanmove_shared.outbox import is_outbox_item, read_outbox_item, type_item
from urbanmove_shared.ports import EventPublisher
from urbanmove_shared.transactions import (ConditionCheck, Delete, Operation, Put, TransactionCanceled,
                                           Update, key_of)


class InMemoryTransactionalTable:
    def __init__(self, publisher: EventPublisher | None = None) -> None:
        """`publisher`: si se da, publica cada evento del outbox al confirmar su transacción,
        como DynamoDB Streams + `outbox-relay` en AWS. Sin él, los eventos solo quedan en la tabla."""
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.stream: list[dict[str, Any]] = []
        self._seq = 0
        self._publisher = publisher
        self._lock = Lock()

    @staticmethod
    def _validar_tipos(op: Operation) -> None:
        """Solo str/int (como dice `transactions.py`): lo que se guarda aquí debe poder guardarse
        igual en DynamoDB. `bool` se rechaza aunque sea subclase de int."""
        if isinstance(op, Put):
            valores = op.item
        elif isinstance(op, Update):
            valores = {**op.set, **op.expect}
        else:
            valores = op.expect
        for nombre, valor in valores.items():
            if isinstance(valor, bool) or not isinstance(valor, (str, int)):
                raise ValueError(f"el atributo '{nombre}' debe ser str o int, no {type(valor).__name__}")
        pk, sk = key_of(op)
        if not isinstance(pk, str) or not isinstance(sk, str):
            raise ValueError("PK y SK deben ser str")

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
        for op in ops:
            self._validar_tipos(op)
        claves = [key_of(op) for op in ops]
        if len(set(claves)) != len(claves):
            raise ValueError("DynamoDB rechaza dos operaciones sobre el mismo ítem en una transacción")
        with self._lock:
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
            # Dentro del candado: los eventos salen en el mismo orden en que se confirmaron.
            if self._publisher is not None:
                for op in ops:
                    if isinstance(op, Put) and is_outbox_item(op.item):
                        evento_outbox = read_outbox_item(op.item)
                        self._publisher.publish(evento_outbox.topic, evento_outbox.envelope)

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        """Copia del ítem: modificarla no cambia la tabla, como en DynamoDB."""
        with self._lock:
            item = self.items.get((pk, sk))
            return None if item is None else dict(item)
