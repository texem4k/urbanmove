"""Consumidor de la cola de Disponibilidad: lee eventos, los aplica y los confirma.

Un mensaje que falla se anota y no se confirma: SQS lo vuelve a entregar y, tras varios
intentos, lo manda a la DLQ. Así se arreglan solos los eventos que llegan desordenados.
"""
from __future__ import annotations

import logging
from threading import Event

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.logging import set_correlation_id
from urbanmove_shared.ports import EventConsumer

from domain.state_machine import IllegalTransition
from domain.vehicle import InvalidVehicle
from ports import ConcurrentUpdate
from translation import VEHICLE_EVENTS, ZONE_EVENTS, InvalidEvent, to_vehicle_event, to_zone_limits
from use_cases import AvailabilityUseCases

logger = logging.getLogger(__name__)

_EXPECTED_ERRORS = (IllegalTransition, InvalidVehicle, InvalidEvent, ConcurrentUpdate)


class AvailabilityConsumer:
    IDLE_SECONDS = 1
    RETRY_SECONDS = 5

    def __init__(self, queue: EventConsumer, use_cases: AvailabilityUseCases) -> None:
        self._queue = queue
        self._use_cases = use_cases

    def run(self, stop: Event) -> None:
        """Procesa mensajes hasta que se active `stop` (lo hace main.py al apagarse el servicio).
        Un fallo de la cola no lo detiene."""
        while not stop.is_set():
            try:
                recibidos = self.process_batch()
            except Exception:
                logger.exception("fallo al leer o confirmar mensajes de la cola")
                stop.wait(self.RETRY_SECONDS)
                continue
            if not recibidos:
                stop.wait(self.IDLE_SECONDS)

    def process_batch(self) -> int:
        """Lee un lote y devuelve cuántos mensajes traía. Uno que falla no detiene a los demás."""
        deliveries = self._queue.poll()
        for delivery in deliveries:
            if self._process(delivery.envelope):
                self._queue.ack(delivery)
        return len(deliveries)

    def _process(self, envelope: Envelope) -> bool:
        """Devuelve True si el mensaje se puede confirmar."""
        set_correlation_id(envelope.correlation_id)  # aparece en todas las líneas del log
        contexto = {"event_id": envelope.event_id, "event_type": envelope.event_type}
        try:
            self._apply(envelope)
        except _EXPECTED_ERRORS as error:
            logger.warning("evento no aplicado: %s", error, extra=contexto)
            return False
        except Exception:  # p. ej. la base de datos no responde: también se reintenta
            logger.exception("error inesperado al aplicar el evento", extra=contexto)
            return False
        return True

    def _apply(self, envelope: Envelope) -> None:
        if envelope.event_type in VEHICLE_EVENTS:
            self._use_cases.apply_vehicle_event(to_vehicle_event(envelope))
        elif envelope.event_type in ZONE_EVENTS:
            self._use_cases.apply_zone_event(to_zone_limits(envelope), envelope.timestamp)
        else:
            # No debería llegar (SNS filtra por event_type). Se confirma para no llenar la DLQ.
            logger.info("evento ignorado", extra={"event_type": envelope.event_type})
