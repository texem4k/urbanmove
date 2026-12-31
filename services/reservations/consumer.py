"""Eventos que consume Reservas: traduce evento <-> dominio.

El bucle (leer, confirmar, reintentar) es el de `shared/urbanmove_shared/consumer_loop.py`: aquí solo
se decide qué hace cada evento. Todo es idempotente, porque un evento puede llegar dos veces.
"""
from __future__ import annotations

import uuid

from services.reservations.domain.service import ReservationService
from urbanmove_shared.consumer_loop import Handler
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger

ORIGEN = "rides"  # `RideStarted` solo lo puede emitir Viajes
logger = get_logger(__name__)


def handle(event: Envelope, service: ReservationService) -> None:
    if event.event_type != "RideStarted":
        return
    if event.source != ORIGEN:
        # Se confirma sin aplicarlo: reintentarlo no cambiaría nada.
        logger.warning("evento de un origen no esperado: se ignora",
                       extra={"event_id": event.event_id, "event_type": event.event_type, "source": event.source})
        return
    reservation_id = event.data.get("reservation_id")
    if reservation_id is None:
        return  # viaje sin reserva previa: no hay nada que completar
    try:
        canonico = isinstance(reservation_id, str) and str(uuid.UUID(reservation_id)) == reservation_id
    except ValueError:
        canonico = False
    if not canonico:
        raise EnvelopeError("'reservation_id' no es un UUID")
    service.complete(reservation_id)


def handler(service: ReservationService) -> Handler:
    """Lo que necesitan `process_batch` y `ConsumerWorker` de `shared`."""
    return lambda event: handle(event, service)
