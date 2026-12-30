"""Bucle de consumo: `process_batch`, `ConsumerWorker` y `build_consumer` con SQS (moto)."""
import json
import threading

import boto3
import pytest
from moto import mock_aws

from urbanmove_shared import consumer_loop
from urbanmove_shared.adapters import factory
from urbanmove_shared.adapters.aws.sqs_consumer import SqsConsumer
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.consumer_loop import ConsumerWorker, process_batch
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import get_correlation_id


def _evento(tipo="UserRegistered"):
    return new_event(tipo, "identity", {"user_ref": "r1"})


def test_procesa_y_confirma():
    bus, vistos = InMemoryBus(), []
    eventos = [_evento(), _evento()]
    for e in eventos:
        bus.publish("domain", e)
    assert process_batch(bus, lambda e: vistos.append((e.event_id, get_correlation_id()))) == 2
    assert vistos == [(e.event_id, e.correlation_id) for e in eventos]
    bus.redeliver_unacked()
    assert bus.poll() == []  # confirmados: no vuelven


def test_un_fallo_no_para_el_lote_y_ese_evento_se_reintenta(caplog):
    bus = InMemoryBus()
    malo, bueno = _evento("UserDeactivated"), _evento()

    def handle(e):
        if e.event_id == malo.event_id:
            raise RuntimeError("fallo del dominio")
    bus.publish("domain", malo)
    bus.publish("domain", bueno)
    assert process_batch(bus, handle) == 1
    bus.redeliver_unacked()
    assert [d.envelope.event_id for d in bus.poll()] == [malo.event_id]
    assert [r.event_id for r in caplog.records] == [malo.event_id]


def test_el_worker_procesa_en_segundo_plano_y_para():
    bus, procesado = InMemoryBus(), threading.Event()
    worker = ConsumerWorker(bus, lambda _: procesado.set())
    worker.start()
    try:
        bus.publish("domain", _evento())
        assert procesado.wait(5)
    finally:
        worker.stop()
    assert not worker.running


def test_el_worker_sobrevive_a_un_fallo_al_leer(monkeypatch):
    monkeypatch.setattr(consumer_loop, "ESPERA_TRAS_ERROR", 0.01)
    bus, procesado, fallos = InMemoryBus(), threading.Event(), []
    poll = bus.poll

    def poll_que_falla_una_vez(*args):
        if not fallos:
            fallos.append(1)
            raise ConnectionError("sin red")
        return poll(*args)

    monkeypatch.setattr(bus, "poll", poll_que_falla_una_vez)
    bus.publish("domain", _evento())
    worker = ConsumerWorker(bus, lambda _: procesado.set())
    worker.start()
    try:
        assert procesado.wait(5) and fallos
    finally:
        worker.stop()


def test_build_consumer_exige_nombre():
    with pytest.raises(ConfigError):
        factory.build_consumer(Settings.from_env({"BACKEND": "memory"}), "")


def test_build_consumer_con_sqs(monkeypatch):
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    settings = Settings.from_env({"BACKEND": "aws", "RESOURCE_PREFIX": "um-x-", "AWS_REGION": "us-east-1"})
    with mock_aws():
        sqs = boto3.client("sqs", region_name="us-east-1")
        url = sqs.create_queue(QueueName="um-x-identity")["QueueUrl"]
        evento = _evento()
        # Como lo entrega SNS a la cola: el evento va dentro de "Message".
        sqs.send_message(QueueUrl=url, MessageBody=json.dumps({"TopicArn": "arn", "Message": evento.to_json()}))
        consumer = factory.build_consumer(settings, "identity")
        assert isinstance(consumer, SqsConsumer)
        assert process_batch(consumer, lambda _: None) == 1
        assert sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"])[
            "Attributes"]["ApproximateNumberOfMessages"] == "0"
