"""Adaptadores AWS del outbox contra moto (simula DynamoDB y SNS en el propio proceso)."""
import json
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from moto import mock_aws

from urbanmove_shared.adapters.aws.dynamodb_processed_events import DynamoProcessedEvents
from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable
from urbanmove_shared.adapters.aws.sns_publisher import SnsPublisher
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.processed_events import EventInProgress, InMemoryProcessedEvents, process_once
from urbanmove_shared.envelope import new_event
from urbanmove_shared.outbox import build_outbox_item
from urbanmove_shared.ports import EventPublisher, ProcessedEvents
from urbanmove_shared.transactions import Put, TransactionCanceled

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)
REGION = "us-east-1"


@pytest.fixture(autouse=True)
def _credenciales_falsas(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)


@pytest.fixture
def ddb():
    with mock_aws():
        c = boto3.client("dynamodb", region_name=REGION)
        c.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                       AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                             {"AttributeName": "SK", "AttributeType": "S"}],
                       KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                  {"AttributeName": "SK", "KeyType": "RANGE"}])
        yield c


def reservar(tabla, vehiculo, reserva):
    e = new_event("ReservationCreated", "reservations", {"reservation_id": reserva})
    tabla.transact_write([
        Put({"PK": f"RES#{reserva}", "SK": "META"}),
        Put({"PK": f"LOCK#{vehiculo}", "SK": "LOCK"}, if_not_exists=True),
        Put(build_outbox_item("domain", e, AHORA)),
    ])
    return e


def test_transaccion_real_y_rollback(ddb):
    tabla = DynamoTransactionalTable(ddb, "t")
    e = reservar(tabla, "v1", "r1")
    assert "Item" in ddb.get_item(TableName="t", Key={"PK": {"S": f"OUTBOX#{e.event_id}"}, "SK": {"S": "EVENT"}})
    with pytest.raises(TransactionCanceled):
        reservar(tabla, "v1", "r2")  # el cerrojo ya existe
    cuenta = ddb.scan(TableName="t")["Count"]
    assert cuenta == 3  # r1, LOCK y outbox de r1; nada de r2


def test_sns_publica_con_atributo_event_type():
    with mock_aws():
        sns, sqs = boto3.client("sns", region_name=REGION), boto3.client("sqs", region_name=REGION)
        arns = {t: sns.create_topic(Name=f"um-{t}")["TopicArn"] for t in ("domain", "interactions", "platform")}
        url = sqs.create_queue(QueueName="q")["QueueUrl"]
        qarn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sns.subscribe(TopicArn=arns["domain"], Protocol="sqs", Endpoint=qarn)
        pub = SnsPublisher(sns, arns)
        assert isinstance(pub, EventPublisher)
        e = new_event("RideFinished", "rides", {"ride_id": "r1"})
        pub.publish("domain", e)
        cuerpo = json.loads(sqs.receive_message(QueueUrl=url)["Messages"][0]["Body"])
        assert json.loads(cuerpo["Message"])["event_id"] == e.event_id
        assert cuerpo["MessageAttributes"]["event_type"]["Value"] == "RideFinished"
        with pytest.raises(ValueError):
            pub.publish("otro", e)
        with pytest.raises(ValueError):
            SnsPublisher(sns, {"domain": arns["domain"]})


def test_processed_events_dynamodb_ciclo_y_alquiler(ddb):
    reloj = FixedClock(AHORA)
    p = DynamoProcessedEvents(ddb, "t", reloj, lease_segundos=60)
    assert isinstance(p, ProcessedEvents)
    e = new_event("X", "s", {})
    assert p.try_start(e.event_id) is True
    assert p.try_start(e.event_id) is False        # alquiler vigente
    p.release(e.event_id)
    assert p.try_start(e.event_id) is True         # liberado: reintento inmediato
    reloj.advance(timedelta(seconds=61))
    assert p.try_start(e.event_id) is True         # alquiler caducado (proceso caído)
    p.complete(e.event_id)
    reloj.advance(timedelta(days=1))
    assert p.try_start(e.event_id) is False        # hecho: nunca más
    assert process_once(p, new_event("X", "s", {}), lambda _: None) is True


@pytest.mark.parametrize("backend", ["memory", "dynamodb"])
def test_un_evento_a_medias_no_se_da_por_duplicado(ddb, backend):
    """Un proceso muere a mitad: el evento se reintenta hasta que alguien lo termina."""
    reloj, vistos, e = FixedClock(AHORA), [], new_event("X", "s", {})
    p = (InMemoryProcessedEvents(reloj, lease_segundos=60) if backend == "memory"
         else DynamoProcessedEvents(ddb, "t", reloj, lease_segundos=60))
    assert p.is_done(e.event_id) is False
    p.try_start(e.event_id)  # y muere aquí
    with pytest.raises(EventInProgress):
        process_once(p, e, vistos.append)
    assert p.is_done(e.event_id) is False and vistos == []
    reloj.advance(timedelta(seconds=61))
    assert process_once(p, e, vistos.append) is True
    assert process_once(p, e, vistos.append) is False
    assert p.is_done(e.event_id) is True and vistos == [e]
