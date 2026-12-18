"""Lambda `outbox-relay` (plan §6): DynamoDB Streams -> SNS.

Delgada: `lambda_handler` traduce el evento de AWS y `relay_records` es la función pura.
Configurar el event source mapping con `ReportBatchItemFailures`, filtro `eventName=INSERT`
y destino de error SQS (DLQ). Streams descarta los registros a las 24 h.
Ante un fallo se devuelve ese registro y todos los siguientes del lote, para conservar el orden.
"""
from __future__ import annotations

import logging
from typing import Any

from urbanmove_shared.outbox import is_outbox_item, read_outbox_item, untype
from urbanmove_shared.ports import EventPublisher, MetricsSink

log = logging.getLogger("outbox_relay")


def relay_records(records: list[dict[str, Any]], publisher: EventPublisher,
                  metrics: MetricsSink) -> dict[str, list[dict[str, str]]]:
    """Publica los INSERT de outbox. Ignora otros registros (entidades, REMOVE por TTL).
    Idempotente a nivel de sistema: un reintento republica el mismo `event_id`."""
    fallos: list[dict[str, str]] = []
    publicados = 0
    for i, registro in enumerate(records):
        if registro.get("eventName") != "INSERT":
            continue
        imagen = registro.get("dynamodb", {}).get("NewImage", {})
        try:
            item = untype(imagen)
            if not is_outbox_item(item):
                continue
            evento = read_outbox_item(item)
            publisher.publish(evento.topic, evento.envelope)
            publicados += 1
        except Exception as exc:  # noqa: BLE001 - cualquier fallo debe reintentarse o ir a la DLQ
            # Nunca se registra el contenido del evento: puede tener datos personales.
            log.error("fallo al publicar el outbox: %s", type(exc).__name__)
            fallos = [{"itemIdentifier": r["dynamodb"]["SequenceNumber"]} for r in records[i:]
                      if r.get("eventName") == "INSERT"]
            break
    if publicados:
        metrics.emit("OutboxPublished", publicados)
    if fallos:
        metrics.emit("OutboxPublishFailed", 1)
    return {"batchItemFailures": fallos}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    from urbanmove_shared.adapters.factory import build_metrics_sink, build_publisher
    from urbanmove_shared.config import Settings
    settings = Settings.from_env()
    return relay_records(event.get("Records", []), build_publisher(settings), build_metrics_sink(settings))
