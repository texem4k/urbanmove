"""Eventos que consume Perfiles: traduce evento <-> dominio.

El bucle (leer, confirmar, reintentar) es el de `shared/urbanmove_shared/consumer_loop.py`: aquí solo
se decide qué hace cada evento. Todo es idempotente, porque un evento puede llegar dos veces.
"""
from __future__ import annotations

from services.profiles.domain.service import ProfileService
from urbanmove_shared.consumer_loop import Handler
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger

ORIGEN = "identity"  # `UserRegistered` solo lo puede emitir Identidad
logger = get_logger(__name__)


def handle(event: Envelope, service: ProfileService) -> None:
    if event.event_type != "UserRegistered":
        return
    if event.source != ORIGEN:
        # Se confirma sin aplicarlo: reintentarlo no cambiaría nada.
        logger.warning("evento de un origen no esperado: se ignora",
                       extra={"event_id": event.event_id, "event_type": event.event_type, "source": event.source})
        return
    ref = event.data.get("user_ref")
    if not isinstance(ref, str) or not ref:
        raise EnvelopeError("'user_ref' falta o no es un texto no vacío")
    service.create_empty(ref)


def handler(service: ProfileService) -> Handler:
    """Lo que necesitan `process_batch` y `ConsumerWorker` de `shared`."""
    return lambda event: handle(event, service)
