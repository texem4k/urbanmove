"""Tabla transaccional en memoria: simula `TransactWriteItems` y el stream de DynamoDB.

`transact_write` aplica todas las operaciones o ninguna, igual que DynamoDB: si una condición
falla se lanza `TransactionCanceled` y no se escribe nada (tampoco el outbox).
Cada escritura genera un registro en `stream` con el formato de Streams (INSERT/MODIFY/REMOVE).
"""
from __future__ import annotations

from threading import Lock
from typing import Any

from urbanmove_shared.outbox import is_outbox_item, read_outbox_item, type_item
from urbanmove_shared.ports import EventPublisher
from urbanmove_shared.transactions import (ConditionCheck, Delete, Operation, Put, TransactionCanceled,
                                           Update, key_of)

MAX_OPERACIONES = 100  # límite de TransactWriteItems


def _numero_valido(n: int) -> bool:
    """DynamoDB guarda hasta 38 cifras significativas y magnitudes por debajo de 10^126."""
    return abs(n) < 10 ** 126 and len(str(abs(n)).rstrip("0")) <= 38


class InMemoryTransactionalTable:
    """Tabla transaccional para tests y desarrollo sin AWS.

    `transact_write`, `get`, `query` y `scan` se pueden llamar desde varios hilos (FastAPI atiende los endpoints
    síncronos en varios). `items` y `stream` se leen sin candado: son solo para inspeccionar en tests.

    `publisher`: si se da, publica cada evento del outbox al confirmar su transacción, como
    DynamoDB Streams + `outbox-relay` en AWS. Sin él, los eventos solo quedan en la tabla.
    """

    def __init__(self, publisher: EventPublisher | None = None) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.stream: list[dict[str, Any]] = []
        self._seq = 0
        self._publisher = publisher
        self._lock = Lock()

    @staticmethod
    def _validar(op: Operation) -> None:
        """Rechaza con ValueError lo que DynamoDB rechazaría o guardaría distinto de como se escribió.

        Solo str/int exactos (como dice `transactions.py`): ni `bool` ni subclases como un `Enum`,
        que se leerían de vuelta con otro tipo. Claves de texto no vacías, que un `Update` no puede
        cambiar, y números de como mucho 38 cifras significativas.
        """
        if isinstance(op, Put):
            if "PK" not in op.item or "SK" not in op.item:
                raise ValueError("el ítem de un Put debe tener PK y SK")
            grupos = [op.item]
        elif isinstance(op, Update):
            if not op.set:
                raise ValueError("un Update debe cambiar al menos un atributo")
            if "PK" in op.set or "SK" in op.set:
                raise ValueError("un Update no puede cambiar PK ni SK")
            grupos = [op.set, op.expect]
        else:
            grupos = [op.expect]
        pk, sk = key_of(op)
        if type(pk) is not str or type(sk) is not str or not pk or not sk:
            raise ValueError("PK y SK deben ser str no vacíos")
        for valores in grupos:
            for nombre, valor in valores.items():
                if type(valor) not in (str, int):
                    raise ValueError(f"el atributo '{nombre}' debe ser str o int, no {type(valor).__name__}")
                if type(valor) is int and not _numero_valido(valor):
                    raise ValueError(f"el atributo '{nombre}' no cabe en un número de DynamoDB")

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
        if len(ops) > MAX_OPERACIONES:
            raise ValueError(f"DynamoDB admite como mucho {MAX_OPERACIONES} operaciones por transacción")
        for op in ops:
            self._validar(op)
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

    def query(self, key: tuple[str, str | int], sort_key: str, *, index: str | None = None,
              up_to: str | int | None = None, limit: int = 100, descending: bool = False) -> list[dict[str, Any]]:
        """Como `Query` de DynamoDB, recorriendo los ítems. `index` no hace falta aquí: solo documenta
        qué índice usaría DynamoDB. Siempre ve la última escritura (un índice real va unos instantes por detrás)."""
        if limit < 1:
            raise ValueError("limit debe ser al menos 1")
        nombre, valor = key
        with self._lock:
            items = [dict(item) for item in self.items.values()
                     if item.get(nombre) == valor and sort_key in item
                     and (up_to is None or item[sort_key] <= up_to)]
        return sorted(items, key=lambda item: item[sort_key], reverse=descending)[:limit]

    def scan(self) -> list[dict[str, Any]]:
        """Copia de todos los ítems, en orden de creación. Solo existe en memoria; `query` existe en los
        dos backends."""
        with self._lock:
            return [dict(item) for item in self.items.values()]
