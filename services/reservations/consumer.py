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
    if event.data.get("reservation_id") is None:
        return  # viaje sin reserva previa: no hay nada que completar
    # Contrato con Viajes: con la reserva van el vehículo y el usuario del viaje, para comprobar que son los suyos.
    reservation_id, vehicle_id = _uuid(event, "reservation_id"), _uuid(event, "vehicle_id")
    user_ref = event.data.get("user_ref")
    if not isinstance(user_ref, str) or not user_ref:
        raise EnvelopeError("falta 'user_ref'")
    service.complete(reservation_id, vehicle_id, user_ref)


def _uuid(event: Envelope, campo: str) -> str:
    """En forma canónica, como se guardan: si no, la comparación con la reserva fallaría."""
    valor = event.data.get(campo)
    try:
        canonico = isinstance(valor, str) and str(uuid.UUID(valor)) == valor
    except ValueError:
        canonico = False
    if not canonico:
        raise EnvelopeError(f"'{campo}' falta o no es un UUID")
    return valor


def handler(service: ReservationService) -> Handler:
    """Lo que necesitan `process_batch` y `ConsumerWorker` de `shared`."""
    return lambda event: handle(event, service)
