"""Lambda `outbox-relay` (plan §6): DynamoDB Streams -> SNS.

Delgada: `lambda_handler` traduce el evento de AWS y `relay_records` es la función pura.
Configurar el event source mapping con `ReportBatchItemFailures`, filtro `eventName=INSERT`
y destino de error SQS (DLQ). Streams descarta los registros a las 24 h.
Ante un fallo se devuelve ese registro y todos los siguientes del lote, para conservar el orden.
"""
from __future__ import annotations

import logging
from typing import Any

from urbanmove_shared.outbox import OUTBOX_PK_PREFIX, read_outbox_item, untype
from urbanmove_shared.ports import EventPublisher, MetricsSink

log = logging.getLogger("outbox_relay")


def relay_records(records: list[dict[str, Any]], publisher: EventPublisher,
                  metrics: MetricsSink) -> dict[str, list[dict[str, str]]]:
    """Publica los INSERT de outbox. Ignora otros registros (entidades, REMOVE por TTL).
    Idempotente a nivel de sistema: un reintento republica el mismo `event_id`.

    Dos tipos de fallo: un ítem corrupto (ValueError, permanente) se salta con log y métrica
    `OutboxPoisoned`, porque reintentarlo no lo arregla y bloquearía los eventos siguientes (el
    ítem sigue en la tabla hasta su TTL para investigarlo); un fallo al publicar (SNS) es
    transitorio: se devuelve ese registro y los siguientes para que Streams los reintente."""
    fallos: list[dict[str, str]] = []
    publicados = envenenados = 0
    for i, registro in enumerate(records):
        if registro.get("eventName") != "INSERT":
            continue
        imagen = registro.get("dynamodb", {}).get("NewImage", {})
        # Se mira la clave ANTES de leer el resto: las entidades normales pueden llevar tipos
        # (listas, mapas...) que `untype` no entiende y no deben bloquear el stream.
        if not imagen.get("PK", {}).get("S", "").startswith(OUTBOX_PK_PREFIX):
            continue
        # Nunca se registra el contenido del evento: puede tener datos personales.
        try:
            evento = read_outbox_item(untype(imagen))
        except ValueError as exc:  # EnvelopeError y errores de formato
            envenenados += 1
            log.error("ítem de outbox corrupto, se omite: %s", type(exc).__name__)
            continue
        try:
            publisher.publish(evento.topic, evento.envelope)
            publicados += 1
        except Exception as exc:  # noqa: BLE001 - fallo transitorio de SNS: reintentar
            log.error("fallo al publicar el outbox: %s", type(exc).__name__)
            fallos = [{"itemIdentifier": r["dynamodb"]["SequenceNumber"]} for r in records[i:]
                      if r.get("eventName") == "INSERT"]
            break
    if publicados:
        metrics.emit("OutboxPublished", publicados)
    if envenenados:
        metrics.emit("OutboxPoisoned", envenenados)
    if fallos:
        metrics.emit("OutboxPublishFailed", 1)
    return {"batchItemFailures": fallos}


_DEPENDENCIAS: tuple[EventPublisher, MetricsSink] | None = None


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    # Se crean una vez y se reutilizan mientras el entorno de la Lambda siga "caliente".
    global _DEPENDENCIAS
    if _DEPENDENCIAS is None:
        from urbanmove_shared.adapters.factory import build_metrics_sink, build_publisher
        from urbanmove_shared.config import Settings
        settings = Settings.from_env()
        _DEPENDENCIAS = (build_publisher(settings), build_metrics_sink(settings))
    publisher, metrics = _DEPENDENCIAS
    return relay_records(event.get("Records", []), publisher, metrics)
