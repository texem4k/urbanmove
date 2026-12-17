"""Eventos que consume Perfiles: traduce evento <-> dominio.

OJO: todavía no lo arranca nadie. Falta el bucle que llame a `process_batch`, que se hará con el
adaptador de SQS.
"""
from __future__ import annotations

from services.profiles.domain.service import ProfileService
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import EventConsumer

logger = get_logger(__name__)


def handle(event: Envelope, service: ProfileService) -> None:
    if event.event_type != "UserRegistered":
        return
    ref = event.data.get("user_ref")
    if not isinstance(ref, str) or not ref:
        raise EnvelopeError("'user_ref' falta o no es un texto no vacío")
    service.create_empty(ref)


def process_batch(consumer: EventConsumer, service: ProfileService) -> int:
    """Procesa un lote y devuelve cuántos eventos se confirmaron.

    Un fallo no detiene el lote: ese evento queda sin confirmar, la cola lo reintenta y,
    si sigue fallando, acaba en la DLQ.
    """
    confirmados = 0
    for delivery in consumer.poll():
        event = delivery.envelope
        set_correlation_id(event.correlation_id)
        try:
            handle(event, service)
        except Exception:
            logger.exception("evento no procesado", extra={"event_id": event.event_id, "event_type": event.event_type})
            continue
        consumer.ack(delivery)
        confirmados += 1
    return confirmados
