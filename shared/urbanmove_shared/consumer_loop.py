"""Bucle de consumo de eventos de los servicios: leer, procesar y confirmar.

Cada servicio solo escribe `handle(envelope)`, que traduce el evento a su dominio. La entrega es
at-least-once, así que `handle` debe dar el mismo resultado si un evento llega dos veces (o
usar `process_once` de `adapters/memory/processed_events.py`).
Solo biblioteca estándar.
"""
from __future__ import annotations

import threading
from collections.abc import Callable

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import EventConsumer

ESPERA_SIN_MENSAJES = 1.0  # segundos; con SQS la propia lectura ya espera hasta 20 s
ESPERA_TRAS_ERROR = 5.0    # si falla la lectura (red, permisos), para no repetirla sin pausa

Handler = Callable[[Envelope], None]
logger = get_logger(__name__)


def process_batch(consumer: EventConsumer, handle: Handler) -> int:
    """Procesa un lote y devuelve cuántos eventos se confirmaron.

    Un fallo no detiene el lote: ese evento queda sin confirmar, la cola lo reintenta y,
    si sigue fallando, acaba en la DLQ. Nunca se registra el contenido del evento.
    """
    confirmados = 0
    for delivery in consumer.poll():
        event = delivery.envelope
        set_correlation_id(event.correlation_id)
        try:
            handle(event)
        except Exception:
            logger.exception("evento no procesado", extra={"event_id": event.event_id, "event_type": event.event_type})
            continue
        consumer.ack(delivery)
        confirmados += 1
    return confirmados


class ConsumerWorker:
    """Ejecuta `process_batch` en un hilo de fondo hasta que se llame a `stop`.

    `stop` no espera a que termine una lectura en curso (con SQS, hasta 20 s): lo que se haya
    leído y no confirmado vuelve a la cola al vencer el visibility timeout, así que no se pierde.
    """

    def __init__(self, consumer: EventConsumer, handle: Handler, nombre: str = "consumer") -> None:
        self._consumer = consumer
        self._handle = handle
        self._parar = threading.Event()
        # daemon: si el proceso termina con una lectura de SQS en curso, no espera por ella
        self._hilo = threading.Thread(target=self._bucle, name=nombre, daemon=True)

    def start(self) -> None:
        self._hilo.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._parar.set()
        if self._hilo.is_alive():
            self._hilo.join(timeout)

    @property
    def running(self) -> bool:
        return self._hilo.is_alive()

    def _bucle(self) -> None:
        while not self._parar.is_set():
            try:
                procesados = process_batch(self._consumer, self._handle)
            except Exception:  # fallo al leer o confirmar: se registra y se reintenta
                logger.exception("fallo al leer la cola de eventos")
                self._parar.wait(ESPERA_TRAS_ERROR)
                continue
            if not procesados:
                self._parar.wait(ESPERA_SIN_MENSAJES)
