"""Tests del SqsConsumer con cliente falso. Se saltan si el adaptador AWS no está en el repo."""
import json

import pytest

pytest.importorskip("urbanmove_shared.adapters.aws.sqs_consumer")
from urbanmove_shared.adapters.aws.sqs_consumer import SqsConsumer  # noqa: E402
from urbanmove_shared.envelope import new_event  # noqa: E402


def _evento():
    return new_event("RideFinished", "rides", {"ride_id": "r1"})


class FakeSqs:
    def __init__(self, bodies):
        self.messages = [{"Body": b, "ReceiptHandle": f"rh{i}", "MessageId": f"m{i}"}
                         for i, b in enumerate(bodies)]
        self.deleted = []
        self.max_requested = None

    def receive_message(self, QueueUrl, MaxNumberOfMessages, WaitTimeSeconds):
        self.max_requested = MaxNumberOfMessages
        return {"Messages": self.messages}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)


def test_sqs_poll_y_ack():
    ev = _evento()
    sqs = FakeSqs([ev.to_json()])
    c = SqsConsumer(sqs, "url")
    [d] = c.poll()
    assert d.envelope == ev
    c.ack(d)
    assert sqs.deleted == ["rh0"]


def test_sqs_desenvuelve_sns():
    ev = _evento()
    body = json.dumps({"TopicArn": "arn:x", "Message": ev.to_json()})
    [d] = SqsConsumer(FakeSqs([body]), "url").poll()
    assert d.envelope == ev


def test_sqs_mensaje_malo_no_tumba_el_lote():
    ev = _evento()
    sqs = FakeSqs(["no es json", json.dumps({"x": 1}), json.dumps([1]), ev.to_json()])
    deliveries = SqsConsumer(sqs, "url").poll()
    assert [d.envelope for d in deliveries] == [ev]


@pytest.mark.parametrize("pedido,esperado", [(0, 1), (50, 10), (5, 5)])
def test_sqs_limita_max_messages(pedido, esperado):
    sqs = FakeSqs([])
    SqsConsumer(sqs, "url").poll(pedido)
    assert sqs.max_requested == esperado
