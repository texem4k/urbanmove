"""Eventos que consume Identidad: traduce evento <-> dominio."""
from __future__ import annotations

from services.identity.domain.service import IdentityService
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import EventConsumer

logger = get_logger(__name__)


def handle(event: Envelope, service: IdentityService) -> None:
    if event.event_type != "UserDeactivated":
        return
    ref = event.data.get("user_ref")
    if not isinstance(ref, str) or not ref:
        raise EnvelopeError("'user_ref' falta o no es un texto no vacío")
    service.deactivate(ref)


def process_batch(consumer: EventConsumer, service: IdentityService) -> int:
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
