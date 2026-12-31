"""Deduplicación por `event_id` en memoria (escenario C del plan: evento duplicado).

Un evento pasa por "en curso" (con alquiler que caduca) y luego "hecho". Así, si el proceso
se cae sin lanzar excepción, el alquiler vence y el evento se vuelve a procesar.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import Clock

LEASE_SEGUNDOS_DEFECTO = 300


class EventInProgress(Exception):
    """Otro proceso tiene el evento a medias, o murió a mitad. No hay que confirmarlo: la cola debe reintentarlo."""


class InMemoryProcessedEvents:
    def __init__(self, clock: Clock, lease_segundos: int = LEASE_SEGUNDOS_DEFECTO) -> None:
        self._clock = clock
        self._lease = timedelta(seconds=lease_segundos)
        self._en_curso: dict[str, object] = {}  # event_id -> instante en que caduca el alquiler
        self._hechos: set[str] = set()

    def try_start(self, event_id: str) -> bool:
        if event_id in self._hechos:
            return False
        caduca = self._en_curso.get(event_id)
        if caduca is not None and caduca > self._clock.now():
            return False
        self._en_curso[event_id] = self._clock.now() + self._lease
        return True

    def is_done(self, event_id: str) -> bool:
        return event_id in self._hechos

    def complete(self, event_id: str) -> None:
        self._en_curso.pop(event_id, None)
        self._hechos.add(event_id)

    def release(self, event_id: str) -> None:
        self._en_curso.pop(event_id, None)


def process_once(store, envelope: Envelope, handler: Callable[[Envelope], None]) -> bool:
    """Ejecuta `handler` una sola vez por `event_id`. Si falla, libera el alquiler y relanza
    el error para que el reintento de la cola lo procese. Si el proceso muere, el alquiler
    caduca. Devuelve False si ya estaba hecho: se puede confirmar. Si está a medias, lanza
    EventInProgress: darlo por duplicado lo perdería si el otro proceso ha muerto."""
    if not store.try_start(envelope.event_id):
        if store.is_done(envelope.event_id):
            return False
        raise EventInProgress("el evento está a medias en otro proceso")
    try:
        handler(envelope)
    except Exception:
        store.release(envelope.event_id)
        raise
    store.complete(envelope.event_id)
    return True
