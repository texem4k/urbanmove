"""Tabla transaccional en memoria: simula `TransactWriteItems` y el stream de DynamoDB.

`transact_write` aplica todos los puts o ninguno, igual que DynamoDB: si una condición
falla se lanza `TransactionCanceled` y no se escribe nada (tampoco el outbox).
Cada put nuevo genera un registro INSERT en `stream`, con el formato de Streams.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from urbanmove_shared.outbox import type_item


class TransactionCanceled(Exception):
    """Equivale a TransactionCanceledException: ninguna escritura de la transacción se aplicó."""


@dataclass(frozen=True)
class Put:
    item: dict[str, Any]          # valores simples; debe incluir PK y SK
    if_not_exists: bool = False   # condición `attribute_not_exists(PK)`, como el cerrojo LOCK#


class InMemoryTransactionalTable:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.stream: list[dict[str, Any]] = []
        self._seq = 0

    def transact_write(self, puts: list[Put]) -> None:
        if not puts:
            raise ValueError("una transacción necesita al menos una escritura")
        claves = [(p.item["PK"], p.item["SK"]) for p in puts]
        if len(set(claves)) != len(claves):
            raise ValueError("DynamoDB rechaza dos operaciones sobre el mismo ítem en una transacción")
        for clave, p in zip(claves, puts):
            if p.if_not_exists and clave in self.items:
                raise TransactionCanceled("condición no cumplida")
        for clave, p in zip(claves, puts):  # validado todo: ahora se aplica todo
            evento = "MODIFY" if clave in self.items else "INSERT"
            self.items[clave] = dict(p.item)
            self._seq += 1
            self.stream.append({
                "eventName": evento,
                "dynamodb": {"SequenceNumber": f"{self._seq:021d}", "NewImage": type_item(p.item)},
            })

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        return self.items.get((pk, sk))
