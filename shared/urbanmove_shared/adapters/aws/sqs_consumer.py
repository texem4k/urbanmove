"""Consumidor de eventos sobre SQS: implementa `EventConsumer` de ports.py."""
from __future__ import annotations

import json

from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger
from urbanmove_shared.ports import Delivery

_log = get_logger(__name__)


def read_sqs_body(body: str) -> Envelope:
    """El evento que lleva un mensaje de SQS, con o sin el sobre de SNS (`raw_message_delivery`).

    Vale para `SqsConsumer` y para las Lambdas, a las que AWS entrega los mensajes ya leídos.
    Lanza EnvelopeError si no es un evento válido, sin repetir su contenido.
    """
    try:
        payload = json.loads(body)
        if isinstance(payload, dict) and "TopicArn" in payload:
            payload = json.loads(payload["Message"])
    except (ValueError, KeyError, TypeError):
        raise EnvelopeError("el mensaje de SQS no contiene un evento JSON") from None
    return Envelope.from_dict(payload)


class SqsConsumer:
    def __init__(self, client, queue_url: str, wait_seconds: int = 20) -> None:
        self._sqs = client          # boto3.client("sqs"), inyectado: este módulo nunca ve credenciales
        self._queue_url = queue_url
        self._wait = wait_seconds

    def poll(self, max_messages: int = 10) -> list[Delivery]:
        resp = self._sqs.receive_message(
            QueueUrl=self._queue_url,
            MaxNumberOfMessages=max(1, min(max_messages, 10)),   # límite de SQS: 1..10
            WaitTimeSeconds=self._wait,
        )
        deliveries = []
        for msg in resp.get("Messages", []):
            try:
                deliveries.append(Delivery(envelope=read_sqs_body(msg["Body"]), receipt=msg["ReceiptHandle"]))
            except EnvelopeError:
                # Mensaje malo: no se confirma, así SQS lo reintenta y acaba en la DLQ.
                # No se registra el cuerpo (puede llevar datos personales).
                _log.warning("mensaje SQS descartado: no es un evento válido",
                             extra={"message_id": msg.get("MessageId")})
        return deliveries

    def ack(self, delivery: Delivery) -> None:
        self._sqs.delete_message(QueueUrl=self._queue_url, ReceiptHandle=delivery.receipt)
