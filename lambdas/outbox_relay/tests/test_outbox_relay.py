"""Outbox + relay de punta a punta con adaptadores en memoria (sin AWS)."""
from datetime import datetime, timezone

import pytest

from handler import relay_records
from urbanmove_shared.adapters.memory.metrics import InMemoryMetricsSink
from urbanmove_shared.adapters.memory.outbox_table import (InMemoryTransactionalTable, Put,
                                                           TransactionCanceled)
from urbanmove_shared.adapters.memory.processed_events import InMemoryProcessedEvents, process_once
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.envelope import new_event
from urbanmove_shared.outbox import build_outbox_item

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)


def reservar(tabla, vehiculo="v1", reserva="r1"):
    evento = new_event("ReservationCreated", "reservations", {"reservation_id": reserva})
    tabla.transact_write([
        Put({"PK": f"RES#{reserva}", "SK": "META", "vehicle_id": vehiculo}),
        Put({"PK": f"LOCK#{vehiculo}", "SK": "LOCK"}, if_not_exists=True),
        Put(build_outbox_item("domain", evento, AHORA)),
    ])
    return evento


@pytest.fixture
def tabla():
    return InMemoryTransactionalTable()


@pytest.fixture
def metricas():
    return InMemoryMetricsSink()


def test_transaccion_ok_escribe_entidad_y_outbox(tabla, bus, metricas):
    evento = reservar(tabla)
    assert tabla.get("RES#r1", "META") and tabla.get(f"OUTBOX#{evento.event_id}", "EVENT")
    assert relay_records(tabla.stream, bus, metricas) == {"batchItemFailures": []}
    assert bus.published == [("domain", evento)]
    assert metricas.values("OutboxPublished") == [1.0]


def test_rollback_no_deja_ni_entidad_ni_evento(tabla, bus, metricas):
    reservar(tabla, reserva="r1")
    antes = len(tabla.stream)
    with pytest.raises(TransactionCanceled):
        reservar(tabla, reserva="r2")  # mismo vehículo: el cerrojo ya existe
    assert tabla.get("RES#r2", "META") is None
    assert len(tabla.stream) == antes
    relay_records(tabla.stream, bus, metricas)
    assert len(bus.published) == 1


def test_el_relay_ignora_entidades_y_remove(tabla, bus, metricas):
    reservar(tabla)
    remove = {"eventName": "REMOVE", "dynamodb": {"SequenceNumber": "9"}}
    relay_records(tabla.stream + [remove], bus, metricas)
    assert len(bus.published) == 1


class PublicadorFallaEn:
    def __init__(self, n):
        self.n, self.ok = n, []

    def publish(self, topic, envelope):
        if len(self.ok) == self.n:
            raise RuntimeError("SNS caído")
        self.ok.append(envelope)


def test_fallo_devuelve_el_registro_y_los_siguientes(tabla, metricas):
    for i in range(3):
        reservar(tabla, vehiculo=f"v{i}", reserva=f"r{i}")
    inserts = [r for r in tabla.stream if r["dynamodb"]["NewImage"]["PK"]["S"].startswith("OUTBOX#")]
    pub = PublicadorFallaEn(1)
    res = relay_records(inserts, pub, metricas)
    assert [f["itemIdentifier"] for f in res["batchItemFailures"]] == \
        [r["dynamodb"]["SequenceNumber"] for r in inserts[1:]]
    assert len(pub.ok) == 1
    assert metricas.values("OutboxPublishFailed") == [1.0]


def test_ítem_corrupto_se_reporta_como_fallo(bus, metricas):
    roto = {"eventName": "INSERT", "dynamodb": {"SequenceNumber": "1", "NewImage": {
        "PK": {"S": "OUTBOX#x"}, "SK": {"S": "EVENT"}, "topic": {"S": "domain"}, "envelope": {"S": "no es json"}}}}
    assert relay_records([roto], bus, metricas)["batchItemFailures"] == [{"itemIdentifier": "1"}]
    assert bus.published == []


def test_reintento_duplica_y_el_consumidor_deduplica(tabla, bus, metricas):
    evento = reservar(tabla)
    relay_records(tabla.stream, bus, metricas)
    relay_records(tabla.stream, bus, metricas)  # Streams reintenta: at-least-once
    assert len(bus.published) == 2
    vistos, aplicados = InMemoryProcessedEvents(), []
    for d in bus.poll(10):
        process_once(vistos, d.envelope, aplicados.append)
    assert aplicados == [evento]


def test_process_once_permite_reintentar_si_falla():
    vistos, e = InMemoryProcessedEvents(), new_event("X", "s", {})
    with pytest.raises(RuntimeError):
        process_once(vistos, e, lambda _: (_ for _ in ()).throw(RuntimeError()))
    assert process_once(vistos, e, lambda _: None) is True


def test_topic_invalido_rechazado():
    with pytest.raises(ValueError):
        build_outbox_item("otro", new_event("X", "s", {}), AHORA)
