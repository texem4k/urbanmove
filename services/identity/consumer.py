"""Eventos que consume Identidad: traduce evento <-> dominio.

OJO: todavía no lo arranca nadie. Falta el bucle que llame a `process_batch`, que se hará con el
adaptador de SQS.
"""
from __future__ import annotations

from services.identity.domain.service import IdentityService
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import EventConsumer

logger = get_logger(__name__)


def handle(event: Envelope, service: IdentityService) -> None:
    if event.event_type == "UserDeactivated":
        service.deactivate(_texto(event, "user_ref"))
    elif event.event_type == "UserProfileUpdated" and "email_change_id" in event.data:
        service.activate_email(_texto(event, "user_ref"), _texto(event, "email_change_id"))


def _texto(event: Envelope, campo: str) -> str:
    valor = event.data.get(campo)
    if not isinstance(valor, str) or not valor:
        raise EnvelopeError(f"'{campo}' falta o no es un texto no vacío")
    return valor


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
