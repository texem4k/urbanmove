"""TableReservationRepository con la tabla en memoria y con DynamoDB (moto): los dos deben comportarse igual.

Con moto, la tabla tiene los dos índices globales de verdad: así se prueba que las consultas encajan con ellos.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from services.reservations.adapters.table_repository import INDEX_BY_STATUS, INDEX_BY_USER, TableReservationRepository
from services.reservations.domain.errors import ConcurrentUpdate, VehicleNotAvailable
from services.reservations.domain.model import Reservation, ReservationStatus
from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.envelope import new_event

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)
TTL = timedelta(seconds=60)
TABLA = "um-reservations"


def crear_tabla(client):
    def indice(nombre, hash_, range_):
        return {"IndexName": nombre, "Projection": {"ProjectionType": "ALL"},
                "KeySchema": [{"AttributeName": hash_, "KeyType": "HASH"},
                              {"AttributeName": range_, "KeyType": "RANGE"}]}
    client.create_table(
        TableName=TABLA, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                              for a in ("PK", "SK", "user_ref", "created_at", "status", "expires_at")],
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[indice(INDEX_BY_USER, "user_ref", "created_at"),
                                indice(INDEX_BY_STATUS, "status", "expires_at")])


@pytest.fixture(params=["memory", "dynamodb"])
def ctx(request, monkeypatch):
    if request.param == "memory":
        table = InMemoryTransactionalTable()
        yield SimpleNamespace(table=table, repo=TableReservationRepository(table),
                              contar=lambda: len(table.items), backend="memory")
        return
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        crear_tabla(client)
        table = DynamoTransactionalTable(client, TABLA)
        yield SimpleNamespace(table=table, repo=TableReservationRepository(table),
                              contar=lambda: client.scan(TableName=TABLA)["Count"], backend="dynamodb")


def reserva(n=1, vehicle_id="v1", user_ref="ana", creada=AHORA):
    return Reservation(reservation_id=f"r{n}", user_ref=user_ref, vehicle_id=vehicle_id, vehicle_type="bike",
                       zone_id="z1", status=ReservationStatus.PENDING, created_at=creada, expires_at=creada + TTL)


def evento(tipo="VehicleReserved"):
    return new_event(tipo, "reservations", {"reservation_id": "r1"}, ahora=AHORA)


def test_crear_guarda_la_reserva_el_cerrojo_y_el_evento(ctx):
    ctx.repo.create(reserva(), evento())

    assert ctx.repo.get("r1") == replace(reserva(), version=1)
    assert ctx.table.get("LOCK#v1", "LOCK") == {"PK": "LOCK#v1", "SK": "LOCK", "reservation_id": "r1",
                                                "status": "ACTIVE"}
    assert ctx.contar() == 3  # reserva, cerrojo y outbox
    assert ctx.repo.get("no-existe") is None


def test_un_vehiculo_con_cerrojo_activo_no_se_reserva_otra_vez(ctx):
    ctx.repo.create(reserva(), evento())
    elementos = ctx.contar()
    with pytest.raises(VehicleNotAvailable):
        ctx.repo.create(reserva(2), evento())
    assert ctx.contar() == elementos


def test_si_otro_ocupa_el_cerrojo_entre_la_lectura_y_la_escritura_gana_el_primero(ctx, monkeypatch):
    """Lee el cerrojo libre, pero otra reserva lo ocupa antes de escribir: la transacción se cancela."""
    get = ctx.table.get
    monkeypatch.setattr(ctx.table, "get", lambda pk, sk: None if pk == "LOCK#v1" else get(pk, sk))
    ctx.repo.create(reserva(), evento())
    with pytest.raises(VehicleNotAvailable):
        ctx.repo.create(reserva(2), evento())
    monkeypatch.undo()
    assert ctx.table.get("LOCK#v1", "LOCK")["reservation_id"] == "r1"
    assert ctx.repo.get("r2") is None


def test_cerrar_libera_el_cerrojo_sin_borrar_nada_y_la_siguiente_lo_reutiliza(ctx):
    ctx.repo.create(reserva(), evento())
    leida = ctx.repo.get("r1")
    ctx.repo.update(leida, leida.cancelled(AHORA), evento("ReservationCancelled"))

    assert ctx.repo.get("r1") == replace(reserva(), status=ReservationStatus.CANCELLED, ended_at=AHORA, version=2)
    assert ctx.table.get("LOCK#v1", "LOCK")["status"] == "RELEASED"
    elementos = ctx.contar()
    ctx.repo.create(reserva(2), evento())
    assert ctx.table.get("LOCK#v1", "LOCK") == {"PK": "LOCK#v1", "SK": "LOCK", "reservation_id": "r2",
                                                "status": "ACTIVE"}
    assert ctx.contar() == elementos + 2  # la reserva nueva y su evento: el cerrojo es el mismo


def test_confirmar_no_toca_el_cerrojo_y_sin_evento_no_hay_outbox(ctx):
    ctx.repo.create(reserva(), evento())
    leida = ctx.repo.get("r1")
    confirmada = leida.confirmed(AHORA, TTL)
    elementos = ctx.contar()
    ctx.repo.update(leida, confirmada, None)
    assert ctx.repo.get("r1") == replace(confirmada, version=2)
    assert ctx.table.get("LOCK#v1", "LOCK")["status"] == "ACTIVE"
    assert ctx.contar() == elementos


def test_una_reserva_que_cambio_despues_de_leerla_da_conflicto(ctx):
    ctx.repo.create(reserva(), evento())
    leida = ctx.repo.get("r1")
    ctx.repo.update(leida, leida.confirmed(AHORA, TTL), evento("ReservationConfirmed"))
    with pytest.raises(ConcurrentUpdate):
        ctx.repo.update(leida, leida.cancelled(AHORA), evento("ReservationCancelled"))
    assert ctx.repo.get("r1").status == ReservationStatus.CONFIRMED
    assert ctx.table.get("LOCK#v1", "LOCK")["status"] == "ACTIVE"


def test_el_rechazo_solo_guarda_el_evento(ctx):
    ctx.repo.record_rejection(new_event("ReservationRejected", "reservations", {"vehicle_id": "v1"}, ahora=AHORA),
                              AHORA)
    assert ctx.contar() == 1


def test_mis_reservas_y_las_vencidas_por_los_indices(ctx):
    ctx.repo.create(reserva(1, "v1"), evento())
    ctx.repo.create(reserva(2, "v2", creada=AHORA + timedelta(seconds=1)), evento())
    ctx.repo.create(reserva(3, "v3", user_ref="luis", creada=AHORA + timedelta(seconds=90)), evento())

    assert [r.reservation_id for r in ctx.repo.list_by_user("ana", 10)] == ["r2", "r1"]
    assert [r.reservation_id for r in ctx.repo.list_by_user("ana", 1)] == ["r2"]
    assert ctx.repo.list_by_user("nadie", 10) == []
    # Vencen a los 60 s de crearse: a los 61 s, r1 y r2; la de luis aún no.
    assert ctx.repo.due(AHORA + timedelta(seconds=61), 10) == ["r1", "r2"]
    assert ctx.repo.due(AHORA + timedelta(seconds=61), 1) == ["r1"]
    assert ctx.repo.due(AHORA + timedelta(seconds=59), 10) == []


def test_las_vencidas_incluyen_las_confirmadas_y_no_las_cerradas(ctx):
    for n in (1, 2, 3):
        ctx.repo.create(reserva(n, f"v{n}"), evento())
    uno, dos = ctx.repo.get("r1"), ctx.repo.get("r2")
    ctx.repo.update(uno, uno.cancelled(AHORA), evento("ReservationCancelled"))
    ctx.repo.update(dos, dos.confirmed(AHORA, TTL), None)
    assert sorted(ctx.repo.due(AHORA + TTL, 10)) == ["r2", "r3"]


@pytest.mark.parametrize("libre_antes", [False, True])
def test_dos_reservas_simultaneas_del_mismo_vehiculo_solo_gana_una(ctx, monkeypatch, libre_antes):
    """La prueba de la doble reserva del plan (§3.3), con el cerrojo sin crear y con uno ya liberado.

    Todos los hilos leen el cerrojo libre antes de que ninguno escriba: es la carrera que la condición
    de la transacción tiene que resolver. Solo en memoria: moto no admite escrituras concurrentes desde
    varios hilos. En DynamoDB lo garantiza la misma condición.
    """
    if ctx.backend == "dynamodb":
        pytest.skip("moto no admite escrituras concurrentes desde varios hilos")
    if libre_antes:
        ctx.repo.create(reserva(99), evento())
        anterior = ctx.repo.get("r99")
        ctx.repo.update(anterior, anterior.cancelled(AHORA), None)
    hilos = 20
    todos_leyeron = Barrier(hilos, timeout=10)
    get = ctx.table.get

    def leer_y_esperar(pk, sk):
        item = get(pk, sk)
        if pk == "LOCK#v1":
            todos_leyeron.wait()
        return item

    monkeypatch.setattr(ctx.table, "get", leer_y_esperar)

    def intentar(n):
        try:
            ctx.repo.create(reserva(n), evento())
            return True
        except VehicleNotAvailable:
            return False

    with ThreadPoolExecutor(hilos) as pool:
        resultados = list(pool.map(intentar, range(hilos)))
    assert resultados.count(True) == 1
    ganadora = f"r{resultados.index(True)}"
    assert get("LOCK#v1", "LOCK")["reservation_id"] == ganadora
