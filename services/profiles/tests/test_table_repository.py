"""TableProfileRepository con la tabla en memoria y con DynamoDB (moto): los dos deben comportarse igual.

Sin hilos: moto no es seguro con varios a la vez.
"""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from services.profiles.adapters import table_repository
from services.profiles.adapters.table_repository import TableProfileRepository
from services.profiles.domain.errors import ConcurrentUpdate
from services.profiles.domain.model import PersonalData, Profile
from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.envelope import new_event

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)
DATOS = PersonalData("José Pérez", "jose@example.com", "+34600111222")


@pytest.fixture(params=["memory", "dynamodb"])
def ctx(request, monkeypatch):
    if request.param == "memory":
        table = InMemoryTransactionalTable()
        yield SimpleNamespace(table=table, repo=TableProfileRepository(table), contar=lambda: len(table.items))
        return
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(TableName="um-profiles", BillingMode="PAY_PER_REQUEST",
                            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK")],
                            KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                       {"AttributeName": "SK", "KeyType": "RANGE"}])
        table = DynamoTransactionalTable(client, "um-profiles")
        yield SimpleNamespace(table=table, repo=TableProfileRepository(table),
                              contar=lambda: client.scan(TableName="um-profiles")["Count"])


def evento(tipo="UserProfileUpdated"):
    return new_event(tipo, "profiles", {"user_ref": "ana"}, ahora=AHORA)


def test_crear_editar_y_leer(ctx):
    ctx.repo.save(Profile("ana", AHORA, AHORA))
    vacio = ctx.repo.find("ana")
    assert vacio == Profile("ana", AHORA, AHORA, version=1) and ctx.contar() == 1  # sin evento, sin outbox

    ctx.repo.save(vacio.with_personal(DATOS, AHORA + timedelta(hours=1), None), evento())
    leido = ctx.repo.find("ana")
    assert leido.personal == DATOS and leido.version == 2 and type(leido.version) is int
    assert json.loads(ctx.table.get("PROFILE#ana", "PROFILE")["personal"])["full_name"] == "José Pérez"
    assert ctx.contar() == 2


def test_vaciar_un_campo(ctx):
    ctx.repo.save(Profile("ana", AHORA, AHORA, personal=DATOS))
    leido = ctx.repo.find("ana")
    ctx.repo.save(leido.with_personal(replace(DATOS, phone=None), AHORA, None), evento())
    assert ctx.repo.find("ana").personal.phone is None


def test_conflictos(ctx):
    ctx.repo.save(Profile("ana", AHORA, AHORA))
    with pytest.raises(ConcurrentUpdate):  # ya existe
        ctx.repo.save(Profile("ana", AHORA, AHORA), evento())
    leido = ctx.repo.find("ana")
    ctx.repo.save(leido.with_personal(DATOS, AHORA, None), evento())
    with pytest.raises(ConcurrentUpdate):  # versión vieja
        ctx.repo.save(leido.with_personal(replace(DATOS, phone=None), AHORA, None), evento())
    assert ctx.repo.find("ana").personal == DATOS and ctx.contar() == 2


def test_la_baja_conserva_los_datos_y_es_idempotente(ctx):
    ctx.repo.save(Profile("ana", AHORA, AHORA, personal=DATOS))
    ctx.repo.deactivate("ana", AHORA + timedelta(days=1), evento("UserDeactivated"))
    ctx.repo.deactivate("ana", AHORA + timedelta(days=2), evento("UserDeactivated"))  # nada, ni evento
    de_baja = ctx.repo.find("ana")
    assert de_baja == Profile("ana", AHORA, AHORA, personal=DATOS, active=False,
                              deactivated_at=AHORA + timedelta(days=1), version=2)
    assert ctx.table.get("PROFILE#ana", "PROFILE")["status"] == "DEACTIVATED"
    assert ctx.contar() == 2  # el perfil y un solo evento


def test_baja_de_un_perfil_que_no_existe(ctx):
    ctx.repo.deactivate("ana", AHORA, evento("UserDeactivated"))
    assert not ctx.repo.find("ana").active
    with pytest.raises(ConcurrentUpdate):  # un UserRegistered tardío no lo vuelve a crear
        ctx.repo.save(Profile("ana", AHORA, AHORA))


def test_la_baja_reintenta_si_se_cruza_una_edicion(ctx, monkeypatch):
    ctx.repo.save(Profile("ana", AHORA, AHORA, personal=DATOS))
    find, cruces = ctx.repo.find, []

    def find_con_edicion_cruzada(user_ref):
        leido = find(user_ref)
        if not cruces:  # otra petición edita justo después de esta lectura
            cruces.append(1)
            ctx.repo.save(leido.with_personal(replace(DATOS, phone=None), AHORA, None), evento())
        return leido

    monkeypatch.setattr(ctx.repo, "find", find_con_edicion_cruzada)
    ctx.repo.deactivate("ana", AHORA, evento("UserDeactivated"))
    perfil = find("ana")
    assert cruces and not perfil.active and perfil.personal.phone is None


def test_la_baja_se_rinde_tras_varios_choques(ctx, monkeypatch):
    ctx.repo.save(Profile("ana", AHORA, AHORA))
    monkeypatch.setattr(ctx.repo, "find", lambda ref: Profile(ref, AHORA, AHORA, version=99))  # siempre vieja
    with pytest.raises(ConcurrentUpdate):
        ctx.repo.deactivate("ana", AHORA, evento("UserDeactivated"))
    assert table_repository.INTENTOS_BAJA == 3
