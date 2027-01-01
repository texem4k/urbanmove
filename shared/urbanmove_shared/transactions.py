"""Operaciones de una escritura transaccional, como datos (adaptadores AWS y en memoria).

Cada servicio decide qué operaciones arma en su repositorio; el ejecutor
(`transact_write` de la tabla) las aplica todas o ninguna. Valores simples: str/int.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Union, runtime_checkable


class TransactionCanceled(Exception):
    """Equivale a TransactionCanceledException: ninguna escritura de la transacción se aplicó."""


@dataclass(frozen=True)
class Put:
    item: dict[str, Any]          # debe incluir PK y SK
    if_not_exists: bool = False   # condición `attribute_not_exists(PK)`, como el cerrojo LOCK#


@dataclass(frozen=True)
class Update:
    """Cambia atributos de un ítem que debe existir. `expect`: valores que deben tener ahora
    (p. ej. {"status": "PENDING"} para una transición de estado válida)."""
    pk: str
    sk: str
    set: dict[str, Any]
    expect: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Delete:
    """Borra un ítem (p. ej. soltar el cerrojo LOCK#). `must_exist`: falla si no existe."""
    pk: str
    sk: str
    must_exist: bool = False
    expect: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConditionCheck:
    """No escribe nada: solo exige que un ítem exista (o no) y tenga ciertos valores."""
    pk: str
    sk: str
    exists: bool = True
    expect: dict[str, Any] = field(default_factory=dict)


Operation = Union[Put, Update, Delete, ConditionCheck]


@runtime_checkable
class TransactionalTable(Protocol):
    def transact_write(self, ops: list[Operation]) -> None:
        """Aplica todas las operaciones o ninguna. `TransactionCanceled` si falla una condición."""
        ...

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        """El ítem, o None si no existe. Lectura consistente (en DynamoDB, `ConsistentRead`):
        siempre ve la última escritura. Devuelve los mismos valores simples que se escriben
        (str/int, nunca `Decimal`). Modificar el dict devuelto no cambia la tabla."""
        ...

    def query(self, key: tuple[str, str | int], sort_key: str, *, index: str | None = None,
              up_to: str | int | None = None, limit: int = 100, descending: bool = False) -> list[dict[str, Any]]:
        """Ítems cuyo atributo `key[0]` vale `key[1]`, ordenados por `sort_key`; como mucho `limit`.

        - `index`: el índice global de DynamoDB cuya clave es (`key[0]`, `sort_key`). Sin él, la tabla
          base: entonces `key[0]` es "PK" y `sort_key` "SK".
        - `up_to`: solo los ítems con `sort_key` <= `up_to`.
        - Solo cuentan los ítems que tienen los dos atributos, como en un índice de DynamoDB.

        Sobre la tabla base, la lectura es consistente. Sobre un índice, no: DynamoDB los actualiza unos
        instantes después de cada escritura, así que quien vaya a cambiar algo debe volver a leerlo con `get`.
        Los valores, como en `get`.
        """
        ...


def key_of(op: Operation) -> tuple[str, str]:
    if isinstance(op, Put):
        return op.item["PK"], op.item["SK"]
    return op.pk, op.sk
