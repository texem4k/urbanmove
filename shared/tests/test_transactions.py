"""Mismo comportamiento en la tabla en memoria y en DynamoDB (moto): ejecutor de operaciones."""
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.envelope import new_event
from urbanmove_shared.outbox import transact_with_event
from urbanmove_shared.transactions import (ConditionCheck, Delete, Put, TransactionalTable, TransactionCanceled,
                                           Update)

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)


class Vista:
    """Lectura uniforme para los dos backends."""

    def __init__(self, tabla, leer):
        self.tabla, self.leer = tabla, leer


@pytest.fixture(params=["memoria", "dynamodb"])
def vista(request, monkeypatch):
    if request.param == "memoria":
        t = InMemoryTransactionalTable()
        yield Vista(t, lambda pk, sk: t.get(pk, sk))
        return
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "test")
    with mock_aws():
        c = boto3.client("dynamodb", region_name="us-east-1")
        c.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                       AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                             {"AttributeName": "SK", "AttributeType": "S"}],
                       KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                  {"AttributeName": "SK", "KeyType": "RANGE"}])

        def leer(pk, sk):
            item = c.get_item(TableName="t", Key={"PK": {"S": pk}, "SK": {"S": sk}}).get("Item")
            return None if item is None else {k: next(iter(v.values())) for k, v in item.items()}
        yield Vista(DynamoTransactionalTable(c, "t"), leer)


def crear(v, reserva="r1", vehiculo="v1"):
    e = new_event("ReservationCreated", "reservations", {"reservation_id": reserva})
    transact_with_event(v.tabla, [
        Put({"PK": f"RES#{reserva}", "SK": "META", "status": "PENDING"}),
        Put({"PK": f"LOCK#{vehiculo}", "SK": "LOCK"}, if_not_exists=True),
    ], "domain", e, AHORA)
    return e


def test_transact_with_event_guarda_entidad_y_evento(vista):
    e = crear(vista)
    assert vista.leer("RES#r1", "META")["status"] == "PENDING"
    assert vista.leer(f"OUTBOX#{e.event_id}", "EVENT") is not None


def test_update_con_estado_esperado_y_rollback(vista):
    crear(vista)
    e = new_event("ReservationConfirmed", "reservations", {})
    transact_with_event(vista.tabla, [Update("RES#r1", "META", {"status": "CONFIRMED"}, expect={"status": "PENDING"})],
                        "domain", e, AHORA)
    assert vista.leer("RES#r1", "META")["status"] == "CONFIRMED"
    rechazado = new_event("ReservationConfirmed", "reservations", {})
    with pytest.raises(TransactionCanceled):  # ya no está PENDING: transición inválida
        transact_with_event(vista.tabla, [Update("RES#r1", "META", {"status": "CONFIRMED"}, expect={"status": "PENDING"})],
                            "domain", rechazado, AHORA)
    assert vista.leer(f"OUTBOX#{rechazado.event_id}", "EVENT") is None


def test_cancelar_suelta_el_cerrojo(vista):
    crear(vista)
    e = new_event("ReservationCancelled", "reservations", {})
    transact_with_event(vista.tabla, [Update("RES#r1", "META", {"status": "CANCELLED"}),
                                      Delete("LOCK#v1", "LOCK", must_exist=True)], "domain", e, AHORA)
    assert vista.leer("LOCK#v1", "LOCK") is None
    crear(vista, "r2", "v1")  # el vehículo vuelve a poder reservarse


def test_delete_must_exist_y_condition_check(vista):
    with pytest.raises(TransactionCanceled):
        vista.tabla.transact_write([Delete("LOCK#x", "LOCK", must_exist=True)])
    with pytest.raises(TransactionCanceled):
        vista.tabla.transact_write([ConditionCheck("RES#nada", "META"), Put({"PK": "A", "SK": "B"})])
    assert vista.leer("A", "B") is None
    vista.tabla.transact_write([ConditionCheck("RES#nada", "META", exists=False), Put({"PK": "A", "SK": "B"})])
    assert vista.leer("A", "B") is not None


def test_validaciones(vista):
    with pytest.raises(ValueError):
        vista.tabla.transact_write([])
    with pytest.raises(ValueError):  # dos operaciones sobre el mismo ítem
        vista.tabla.transact_write([Put({"PK": "A", "SK": "B"}), Delete("A", "B")])


def test_cumple_el_protocolo(vista):
    assert isinstance(vista.tabla, TransactionalTable)


def test_get_devuelve_none_si_no_existe(vista):
    assert vista.tabla.get("A", "B") is None


def test_get_devuelve_texto_y_enteros_como_se_escribieron(vista):
    item = {"PK": "A", "SK": "B", "texto": "hola", "n": 7, "negativo": -3, "grande": 10 ** 30}
    vista.tabla.transact_write([Put(item)])
    leido = vista.tabla.get("A", "B")
    assert leido == item
    assert all(type(leido[k]) is int for k in ("n", "negativo", "grande"))  # nunca Decimal


def test_get_devuelve_una_copia_y_ve_la_ultima_escritura(vista):
    vista.tabla.transact_write([Put({"PK": "A", "SK": "B", "status": "HELD"})])
    leido = vista.tabla.get("A", "B")
    leido["status"] = "otro"
    assert vista.tabla.get("A", "B")["status"] == "HELD"
    vista.tabla.transact_write([Update("A", "B", {"status": "RELEASED"}, expect={"status": "HELD"})])
    assert vista.tabla.get("A", "B")["status"] == "RELEASED"


@pytest.mark.parametrize("valor", [{"N": "1.5"}, {"BOOL": True}, {"L": []}, {"NULL": True}])
def test_get_rechaza_tipos_que_no_escribe_la_tabla(monkeypatch, valor):
    """Solo en DynamoDB: la tabla en memoria ya no deja escribirlos."""
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "test")
    with mock_aws():
        c = boto3.client("dynamodb", region_name="us-east-1")
        c.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                       AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                             {"AttributeName": "SK", "AttributeType": "S"}],
                       KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                  {"AttributeName": "SK", "KeyType": "RANGE"}])
        c.put_item(TableName="t", Item={"PK": {"S": "A"}, "SK": {"S": "B"}, "raro": valor})
        with pytest.raises(ValueError, match="raro"):
            DynamoTransactionalTable(c, "t").get("A", "B")
