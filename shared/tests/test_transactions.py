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
INDICE = "por-estado"  # status (HASH), fecha (RANGE)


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
                       AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                                             for a in ("PK", "SK", "status", "fecha")],
                       KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                  {"AttributeName": "SK", "KeyType": "RANGE"}],
                       GlobalSecondaryIndexes=[{  # para los tests de `query`
                           "IndexName": INDICE, "Projection": {"ProjectionType": "ALL"},
                           "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"},
                                         {"AttributeName": "fecha", "KeyType": "RANGE"}]}])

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


# --- query ---

def poner(vista, *items):
    vista.tabla.transact_write([Put(item) for item in items])


def test_query_sobre_la_tabla_base(vista):
    poner(vista, *({"PK": "U#1", "SK": sk, "n": i} for i, sk in enumerate(("b", "a", "c"))),
          {"PK": "U#2", "SK": "a"})
    consultar = vista.tabla.query

    assert [i["SK"] for i in consultar(("PK", "U#1"), "SK")] == ["a", "b", "c"]
    assert [i["SK"] for i in consultar(("PK", "U#1"), "SK", descending=True)] == ["c", "b", "a"]
    assert [i["SK"] for i in consultar(("PK", "U#1"), "SK", limit=2)] == ["a", "b"]
    assert [i["SK"] for i in consultar(("PK", "U#1"), "SK", up_to="b")] == ["a", "b"]
    assert consultar(("PK", "U#1"), "SK", up_to="b")[1] == {"PK": "U#1", "SK": "b", "n": 0}  # enteros, no Decimal
    assert consultar(("PK", "nadie"), "SK") == []


def test_query_ve_la_ultima_escritura_en_la_tabla_base(vista):
    poner(vista, {"PK": "U#1", "SK": "a", "status": "HELD"})
    vista.tabla.transact_write([Update("U#1", "a", {"status": "RELEASED"})])
    assert vista.tabla.query(("PK", "U#1"), "SK")[0]["status"] == "RELEASED"


def test_query_sobre_un_indice_solo_ve_los_items_con_sus_dos_atributos(vista):
    poner(vista,
          {"PK": "R#1", "SK": "R", "status": "PENDING", "fecha": "2026-12-01T10:02"},
          {"PK": "R#2", "SK": "R", "status": "PENDING", "fecha": "2026-12-01T10:01"},
          {"PK": "R#3", "SK": "R", "status": "PENDING", "fecha": "2026-12-01T10:09"},
          {"PK": "R#4", "SK": "R", "status": "CANCELLED", "fecha": "2026-12-01T10:00"},
          {"PK": "L#1", "SK": "LOCK", "status": "PENDING"})  # sin `fecha`: fuera del índice
    consultar = vista.tabla.query

    def pks(**kw):
        return [i["PK"] for i in consultar(("status", "PENDING"), "fecha", index=INDICE, **kw)]

    assert pks() == ["R#2", "R#1", "R#3"]
    assert pks(up_to="2026-12-01T10:05") == ["R#2", "R#1"]
    assert pks(up_to="2026-12-01T10:05", limit=1) == ["R#2"]
    assert pks(descending=True) == ["R#3", "R#1", "R#2"]


def test_query_rechaza_un_limite_menor_que_uno(vista):
    with pytest.raises(ValueError):
        vista.tabla.query(("PK", "U#1"), "SK", limit=0)


def test_query_en_dynamodb_sigue_las_paginas_hasta_el_limite():
    """DynamoDB corta una página al llegar a 1 MB aunque no se haya llegado a `Limit`."""
    class Cliente:
        def __init__(self):
            self.llamadas = []

        def query(self, **consulta):
            self.llamadas.append(consulta)
            if len(self.llamadas) == 1:
                return {"Items": [{"PK": {"S": "a"}}], "LastEvaluatedKey": {"PK": {"S": "a"}}}
            return {"Items": [{"PK": {"S": "b"}}, {"PK": {"S": "c"}}]}

    cliente = Cliente()
    assert [i["PK"] for i in DynamoTransactionalTable(cliente, "t").query(("PK", "x"), "SK", limit=3)] == ["a", "b", "c"]
    assert [c["Limit"] for c in cliente.llamadas] == [3, 2]
    assert cliente.llamadas[1]["ExclusiveStartKey"] == {"PK": {"S": "a"}}
    assert cliente.llamadas[0]["ConsistentRead"] is True and "IndexName" not in cliente.llamadas[0]
