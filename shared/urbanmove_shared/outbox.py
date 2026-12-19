"""Outbox: el evento se guarda en la MISMA transacción que el cambio de la entidad (plan §3.3).

DynamoDB Streams entrega el ítem nuevo a la Lambda `outbox-relay`, que lo publica en SNS.
No hay estado "pendiente/enviado": si publicar falla, Streams reintenta el registro.
Por eso la entrega es *at-least-once* y los consumidores deben deduplicar por `event_id`.

Este módulo solo define el formato del ítem y su lectura. Solo biblioteca estándar.
Cada servicio añade `build_outbox_item(...)` a los `TransactItems` de su propia transacción
(reserva + `LOCK#<vehicle_id>` + outbox): si la transacción falla, tampoco hay evento.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.transactions import Operation, Put, TransactionalTable

OUTBOX_PK_PREFIX = "OUTBOX#"
OUTBOX_SK = "EVENT"
TTL_DIAS_DEFECTO = 7
TOPICOS = ("domain", "interactions", "platform")  # plan §5


@dataclass(frozen=True)
class OutboxEvent:
    topic: str
    envelope: Envelope


def build_outbox_item(topic: str, envelope: Envelope, ahora: datetime,
                      ttl_dias: int = TTL_DIAS_DEFECTO) -> dict[str, Any]:
    """Ítem de outbox con valores simples (str/int). El envelope va como texto JSON para
    evitar los `Decimal` de DynamoDB. `ttl` borra el ítem pasado `ttl_dias`; ese borrado
    genera un registro REMOVE en el stream, que el relay ignora."""
    if topic not in TOPICOS:
        raise ValueError(f"topic debe ser uno de {TOPICOS}")
    if ttl_dias < 1:
        raise ValueError("ttl_dias debe ser al menos 1")
    if ahora.tzinfo is None:
        raise ValueError("'ahora' debe tener zona horaria")
    return {
        "PK": f"{OUTBOX_PK_PREFIX}{envelope.event_id}",
        "SK": OUTBOX_SK,
        "topic": topic,
        "event_type": envelope.event_type,
        "envelope": envelope.to_json(),
        "ttl": int((ahora + timedelta(days=ttl_dias)).timestamp()),
    }


def transact_with_event(table: TransactionalTable, ops: list[Operation], topic: str, envelope: Envelope,
                        ahora: datetime, ttl_dias: int = TTL_DIAS_DEFECTO) -> None:
    """Aplica `ops` y guarda el evento en la misma transacción. Es la forma de publicar un
    evento: el ítem de outbox se añade siempre, así no se puede olvidar. Si algo falla,
    `TransactionCanceled` y no se escribe nada (ni cambios ni evento)."""
    table.transact_write([*ops, Put(build_outbox_item(topic, envelope, ahora, ttl_dias))])


def is_outbox_item(item: dict[str, Any]) -> bool:
    pk = item.get("PK")
    return isinstance(pk, str) and pk.startswith(OUTBOX_PK_PREFIX)


def read_outbox_item(item: dict[str, Any]) -> OutboxEvent:
    """Lee un ítem con valores simples. EnvelopeError si está corrupto."""
    topic, texto = item.get("topic"), item.get("envelope")
    if topic not in TOPICOS:
        raise EnvelopeError("el ítem de outbox tiene un 'topic' desconocido")
    if not isinstance(texto, str):
        raise EnvelopeError("el ítem de outbox no tiene 'envelope'")
    return OutboxEvent(topic=topic, envelope=Envelope.from_json(texto))


def untype(image: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Quita los tipos del formato de DynamoDB Streams ({"S": "x"} -> "x"). Solo S y N,
    los únicos que usa el outbox."""
    plano: dict[str, Any] = {}
    for nombre, valor in image.items():
        if "S" in valor:
            plano[nombre] = valor["S"]
        elif "N" in valor:
            plano[nombre] = int(valor["N"])
        else:
            raise EnvelopeError("tipo de atributo no soportado en el outbox")
    return plano


def type_item(item: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Inverso de `untype`; lo usan la tabla en memoria y los tests."""
    return {k: ({"N": str(v)} if isinstance(v, int) and not isinstance(v, bool) else {"S": str(v)})
            for k, v in item.items()}
