"""EventPublisher sobre SNS. `event_type` va como atributo para los filtros de suscripción."""
from __future__ import annotations

from collections.abc import Mapping

from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import TOPICOS


class SnsPublisher:
    def __init__(self, client, topic_arns: Mapping[str, str]) -> None:
        faltan = [t for t in TOPICOS if t not in topic_arns]
        if faltan:
            raise ValueError(f"faltan ARN de tópicos: {faltan}")
        self._client = client
        self._arns = dict(topic_arns)

    def publish(self, topic: str, envelope: Envelope) -> None:
        arn = self._arns.get(topic)
        if arn is None:
            raise ValueError("topic desconocido")
        self._client.publish(
            TopicArn=arn,
            Message=envelope.to_json(),
            MessageAttributes={"event_type": {"DataType": "String", "StringValue": envelope.event_type}},
        )
