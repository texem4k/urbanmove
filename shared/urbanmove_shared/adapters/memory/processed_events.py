"""Deduplicación por `event_id` en memoria (escenario C del plan: evento duplicado)."""
from __future__ import annotations

from collections.abc import Callable

from urbanmove_shared.envelope import Envelope


class InMemoryProcessedEvents:
    def __init__(self) -> None:
        self._vistos: set[str] = set()

    def mark_if_new(self, event_id: str) -> bool:
        """True si es la primera vez que se ve este evento."""
        if event_id in self._vistos:
            return False
        self._vistos.add(event_id)
        return True

    def forget(self, event_id: str) -> None:
        """Para deshacer la marca si el procesamiento falla y debe reintentarse."""
        self._vistos.discard(event_id)


def process_once(store, envelope: Envelope, handler: Callable[[Envelope], None]) -> bool:
    """Ejecuta `handler` una sola vez por `event_id`. Si falla, se desmarca y se relanza
    el error, así el reintento de la cola vuelve a procesarlo. Devuelve False si era duplicado."""
    if not store.mark_if_new(envelope.event_id):
        return False
    try:
        handler(envelope)
    except Exception:
        store.forget(envelope.event_id)
        raise
    return True
