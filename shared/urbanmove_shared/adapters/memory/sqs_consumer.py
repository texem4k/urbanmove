"""Bus de eventos en memoria: implementa EventPublisher y EventConsumer sin AWS. Para tests."""
from __future__ import annotations

from collections import deque

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import Delivery


class InMemoryBus:
    """Hace a la vez de EventPublisher y EventConsumer: en tests comparten estado."""

    def __init__(self) -> None:
        self._pending: deque[Delivery] = deque()
        self._in_flight: dict[str, Delivery] = {}
        self.published: list[tuple[str, Envelope]] = []   # (topic, envelope)

    def publish(self, topic: str, envelope: Envelope) -> None:
        self.published.append((topic, envelope))
        self._pending.append(Delivery(envelope=envelope, receipt=envelope.event_id))

    def poll(self, max_messages: int = 10) -> list[Delivery]:
        out = []
        while self._pending and len(out) < max_messages:
            d = self._pending.popleft()
            self._in_flight[d.receipt] = d
            out.append(d)
        return out

    def ack(self, delivery: Delivery) -> None:
        self._in_flight.pop(delivery.receipt, None)

    def redeliver_unacked(self) -> None:
        """Simula que vence el visibility timeout de SQS."""
        self._pending.extend(self._in_flight.values())
        self._in_flight.clear()
