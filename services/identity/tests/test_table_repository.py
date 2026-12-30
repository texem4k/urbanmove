"""TableAccountRepository con la tabla en memoria y con DynamoDB (moto): los dos deben comportarse igual.

Sin hilos: moto no es seguro con varios a la vez. La concurrencia real la prueba la tabla en memoria
(`test_altas_simultaneas_solo_una_gana` en test_domain.py), que tiene candado como DynamoDB.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from services.identity.adapters.table_repository import TableAccountRepository
from services.identity.domain.errors import ConcurrentUpdate, EmailAlreadyRegistered
from services.identity.domain.model import Account, LoginAttempts, Role
from urbanmove_shared.adapters.aws.dynamodb_table import DynamoTransactionalTable
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.envelope import new_event
from urbanmove_shared.transactions import Update

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)


def crear_tabla(client, nombre):
    """La tabla que debe crear Terraform (docs/infra_owner_a.md)."""
    client.create_table(TableName=nombre, BillingMode="PAY_PER_REQUEST",
                        AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK")],
                        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                   {"AttributeName": "SK", "KeyType": "RANGE"}])


@pytest.fixture(params=["memory", "dynamodb"])
def ctx(request, monkeypatch):
    if request.param == "memory":
        table = InMemoryTransactionalTable()
        yield SimpleNamespace(table=table, repo=TableAccountRepository(table), contar=lambda: len(table.items))
        return
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        crear_tabla(client, "um-identity")
        table = DynamoTransactionalTable(client, "um-identity")
        yield SimpleNamespace(table=table, repo=TableAccountRepository(table),
                              contar=lambda: client.scan(TableName="um-identity")["Count"])


def cuenta(ref="r1", email_hash="h-ana"):
    return Account(ref, Role.USER, AHORA, user_id=f"id-{ref}", email_hash=email_hash, password_hash="$argon2id$x")


def alta(ctx, account):
    ctx.repo.create(account, new_event("UserRegistered", "identity", {"user_ref": account.user_ref}, ahora=AHORA))
    return ctx.repo.find_by_user_ref(account.user_ref)


def test_alta_guarda_cuenta_candado_y_evento(ctx):
    guardada = alta(ctx, cuenta())
    assert guardada == replace(cuenta(), version=1)
    assert type(guardada.version) is int and type(guardada.profile_version_seen) is int  # nunca Decimal
    assert ctx.table.get("EMAIL#h-ana", "EMAIL") == {"PK": "EMAIL#h-ana", "SK": "EMAIL", "user_ref": "r1",
                                                    "status": "ACTIVE"}
    assert ctx.repo.find_by_email_hash("h-ana") == guardada
    assert ctx.contar() == 3  # cuenta, candado y evento


def test_un_correo_ocupado_no_escribe_nada(ctx):
    alta(ctx, cuenta())
    with pytest.raises(EmailAlreadyRegistered):
        alta(ctx, cuenta("r2"))
    assert ctx.repo.find_by_user_ref("r2") is None and ctx.contar() == 3


def test_reservas_ida_y_vuelta(ctx):
    guardada = alta(ctx, cuenta())
    reservada = guardada.with_email_reserved("h-nuevo", 4, "c1")[0]
    ctx.repo.replace(guardada, reservada)
    leida = ctx.repo.find_by_user_ref("r1")
    assert leida == replace(reservada, version=2)
    assert ctx.repo.find_by_email_hash("h-nuevo") == leida  # una reserva también ocupa el correo


def test_version_vieja_no_cambia_nada(ctx):
    guardada = alta(ctx, cuenta())
    ctx.repo.replace(guardada, guardada.with_email_reserved("h-nuevo", 1, "c1")[0])
    with pytest.raises(ConcurrentUpdate):
        ctx.repo.replace(guardada, guardada.with_email_reserved("h-otro", 2, "c2")[0])
    assert ctx.table.get("EMAIL#h-otro", "EMAIL") is None
    assert [c.change_id for c in ctx.repo.find_by_user_ref("r1").email_changes] == ["c1"]


def test_un_correo_liberado_se_marca_y_otro_lo_reutiliza(ctx):
    guardada = alta(ctx, cuenta())
    reservada = guardada.with_email_reserved("h-nuevo", 1, "c1")[0]
    ctx.repo.replace(guardada, reservada)
    activada = ctx.repo.find_by_user_ref("r1")
    ctx.repo.replace(activada, activada.with_profile_saved(1, "c1"))
    assert ctx.table.get("EMAIL#h-ana", "EMAIL")["status"] == "RELEASED"  # marcado, no borrado
    assert ctx.repo.find_by_email_hash("h-ana") is None
    elementos = ctx.contar()

    alta(ctx, cuenta("r2"))  # el correo viejo de r1
    assert ctx.table.get("EMAIL#h-ana", "EMAIL") == {"PK": "EMAIL#h-ana", "SK": "EMAIL", "user_ref": "r2",
                                                    "status": "ACTIVE"}
    assert ctx.contar() == elementos + 2  # la cuenta y su evento: el candado se reutiliza


def test_la_baja_conserva_todo_salvo_la_contrasena_y_libera_los_correos(ctx):
    guardada = alta(ctx, cuenta())
    ctx.repo.replace(guardada, guardada.with_email_reserved("h-nuevo", 1, "c1")[0])
    leida = ctx.repo.find_by_user_ref("r1")
    elementos = ctx.contar()
    ctx.repo.replace(leida, leida.deactivated(AHORA + timedelta(hours=1)))

    de_baja = ctx.repo.find_by_user_ref("r1")
    assert de_baja == replace(leida, active=False, deactivated_at=AHORA + timedelta(hours=1),
                              password_hash="", version=3)
    assert ctx.table.get("ACCOUNT#r1", "ACCOUNT")["password_hash"] == ""  # el atributo sigue, vacío
    assert ctx.table.get("ACCOUNT#r1", "ACCOUNT")["status"] == "DEACTIVATED"
    assert {ctx.table.get(f"EMAIL#{h}", "EMAIL")["status"] for h in ("h-ana", "h-nuevo")} == {"RELEASED"}
    assert ctx.contar() == elementos


def test_si_otro_ocupa_el_correo_mientras_tanto(ctx, monkeypatch):
    """Lee el correo libre, pero otra cuenta lo ocupa antes de escribir: la transacción se cancela."""
    alta(ctx, cuenta("r2"))
    get = ctx.table.get
    lecturas = []

    def lectura_vieja(pk, sk):
        if pk == "EMAIL#h-ana" and not lecturas:
            lecturas.append(pk)
            return None
        return get(pk, sk)

    monkeypatch.setattr(ctx.table, "get", lectura_vieja)
    with pytest.raises(EmailAlreadyRegistered):
        alta(ctx, cuenta("r1"))
    assert lecturas and ctx.repo.find_by_user_ref("r1") is None


def test_intentos_de_login(ctx):
    nuevos = LoginAttempts("r1")
    con_fallo = nuevos.with_attempt(AHORA, timedelta(minutes=15))
    ctx.repo.save_login_attempts(nuevos, con_fallo)
    leidos = ctx.repo.find_login_attempts("r1")
    assert leidos == replace(con_fallo, version=1)
    assert ctx.table.get("ATTEMPTS#r1", "LOGIN")["blocked_until"] == ""  # sin nulos
    with pytest.raises(ConcurrentUpdate):  # versión vieja
        ctx.repo.save_login_attempts(nuevos, con_fallo)
    bloqueados = leidos.with_block(AHORA, timedelta(minutes=15))
    ctx.repo.save_login_attempts(leidos, bloqueados)
    with pytest.raises(ConcurrentUpdate):  # versión vieja, ya en un `Update`
        ctx.repo.save_login_attempts(leidos, leidos.cleared())
    assert ctx.repo.find_login_attempts("r1").blocked_until is not None
    ctx.repo.save_login_attempts(ctx.repo.find_login_attempts("r1"), bloqueados.cleared())
    assert ctx.repo.find_login_attempts("r1") == replace(LoginAttempts("r1"), version=3) and ctx.contar() == 1


def test_si_otro_ocupa_un_correo_liberado_mientras_tanto(ctx, monkeypatch):
    """Lee el candado como RELEASED, pero otra cuenta ya lo ha ocupado: no se lo quita."""
    guardada = alta(ctx, cuenta())
    ctx.repo.replace(guardada, guardada.deactivated(AHORA))  # libera h-ana
    alta(ctx, cuenta("r2"))  # y r2 lo ocupa
    liberado = {"PK": "EMAIL#h-ana", "SK": "EMAIL", "user_ref": "r1", "status": "RELEASED"}
    get = ctx.table.get
    monkeypatch.setattr(ctx.table, "get", lambda pk, sk: dict(liberado) if pk == "EMAIL#h-ana" else get(pk, sk))
    with pytest.raises(ConcurrentUpdate):  # con la lectura vieja no se ve de quién es
        alta(ctx, cuenta("r3"))
    monkeypatch.setattr(ctx.table, "get", get)
    assert ctx.table.get("EMAIL#h-ana", "EMAIL")["user_ref"] == "r2"
    assert ctx.repo.find_by_user_ref("r3") is None


def test_nunca_libera_un_correo_de_otra_cuenta(ctx):
    """Aunque la cuenta crea que el correo es suyo, solo lo libera si el candado lo confirma."""
    guardada = alta(ctx, cuenta())
    ctx.table.transact_write([Update("EMAIL#h-ana", "EMAIL", {"user_ref": "r2"})])  # estado que no debería darse
    with pytest.raises((ConcurrentUpdate, EmailAlreadyRegistered)):
        ctx.repo.replace(guardada, guardada.deactivated(AHORA))
    assert ctx.table.get("EMAIL#h-ana", "EMAIL") == {"PK": "EMAIL#h-ana", "SK": "EMAIL", "user_ref": "r2",
                                                    "status": "ACTIVE"}
    assert ctx.repo.find_by_user_ref("r1").active
