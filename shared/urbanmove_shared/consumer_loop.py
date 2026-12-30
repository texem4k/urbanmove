"""Bucle de consumo de eventos de los servicios: leer, procesar y confirmar.

Cada servicio solo escribe `handle(envelope)`, que traduce el evento a su dominio. La entrega es
at-least-once, así que `handle` debe dar el mismo resultado si un evento llega dos veces (o
usar `process_once` de `adapters/memory/processed_events.py`).
Solo biblioteca estándar.
"""
from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import Delivery, EventConsumer

ESPERA_SIN_MENSAJES = 1.0  # segundos; con SQS la propia lectura ya espera hasta 20 s
ESPERA_TRAS_ERROR = 5.0    # si falla la lectura (red, permisos), para no repetirla sin pausa
# ECS mata la tarea 30 s después de pedirle que pare, y uvicorn usa hasta 20 en cerrar las conexiones.
# Si una lectura de SQS (hasta 20 s) no acaba a tiempo, no se pierde nada: lo no confirmado vuelve a la cola.
ESPERA_AL_PARAR = 8.0
FALLOS_PARA_ENFERMAR = 5   # lecturas fallidas seguidas (unos 25 s) antes de dejar de estar sano

Handler = Callable[[Envelope], None]
logger = get_logger(__name__)


def process_batch(consumer: EventConsumer, handle: Handler) -> int:
    """Procesa un lote y devuelve cuántos eventos se confirmaron.

    Un fallo no detiene el lote: ese evento queda sin confirmar, la cola lo reintenta y,
    si sigue fallando, acaba en la DLQ. Nunca se registra el contenido del evento.
    Cada evento se procesa en su propio contexto, así que su `correlation_id` no se queda en el hilo.
    """
    return sum(contextvars.copy_context().run(_procesar, consumer, delivery, handle)
               for delivery in consumer.poll())


def _procesar(consumer: EventConsumer, delivery: Delivery, handle: Handler) -> bool:
    event = delivery.envelope
    set_correlation_id(event.correlation_id)
    extra = {"event_id": event.event_id, "event_type": event.event_type}
    try:
        handle(event)
    except Exception:
        logger.exception("evento no procesado", extra=extra)
        return False
    try:
        consumer.ack(delivery)
    except Exception:  # se volverá a entregar: por eso `handle` debe ser idempotente
        logger.exception("evento procesado pero no confirmado", extra=extra)
        return False
    return True


class ConsumerWorker:
    """Ejecuta `process_batch` en un hilo de fondo entre `start` y `stop`. Se puede volver a arrancar.

    Si `stop` vence con una lectura en curso, lo leído y no confirmado vuelve a la cola al vencer el
    visibility timeout, así que no se pierde.
    """

    def __init__(self, consumer: EventConsumer, handle: Handler, nombre: str = "consumer") -> None:
        self._consumer = consumer
        self._handle = handle
        self._nombre = nombre
        self._hilo: threading.Thread | None = None
        self._parar = threading.Event()
        self._fallos_seguidos = 0

    def start(self) -> None:
        if self.running:
            raise RuntimeError("el consumidor ya está en marcha")
        self._parar = threading.Event()  # uno por arranque: un hilo anterior que aún no acabó sigue parado
        self._fallos_seguidos = 0
        # daemon: si el proceso termina con una lectura de SQS en curso, no espera por ella
        self._hilo = threading.Thread(target=self._bucle, args=(self._parar,), name=self._nombre, daemon=True)
        self._hilo.start()

    def stop(self, timeout: float = ESPERA_AL_PARAR) -> None:
        self._parar.set()
        if self._hilo is not None and self._hilo.is_alive():
            self._hilo.join(timeout)

    @property
    def running(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    @property
    def healthy(self) -> bool:
        """Para `/health`: falso si el hilo murió o la cola lleva un rato sin poder leerse.

        Antes del primer `start` es verdadero: todavía no ha fallado nada.
        """
        if self._hilo is None:
            return True
        return self._hilo.is_alive() and self._fallos_seguidos < FALLOS_PARA_ENFERMAR

    def _bucle(self, parar: threading.Event) -> None:
        while not parar.is_set():
            try:
                procesados = process_batch(self._consumer, self._handle)
            except Exception:  # fallo al leer: se registra y se reintenta
                self._fallos_seguidos += 1
                logger.exception("fallo al leer la cola de eventos", extra={"fallos_seguidos": self._fallos_seguidos})
                parar.wait(ESPERA_TRAS_ERROR)
                continue
            self._fallos_seguidos = 0
            if not procesados:
                parar.wait(ESPERA_SIN_MENSAJES)
