"""Tests de la API y del arranque."""
import json
import logging
import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import boto3
import jwt
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from services.identity import main
from services.identity.api import create_app
from services.identity.domain.errors import ConcurrentUpdate
from services.identity.domain.service import IdentityService
from services.identity.main import build_app
from services.identity.tests.test_table_repository import crear_tabla
from urbanmove_shared.adapters.factory import build_publisher, reset_memory_bus
from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import JsonFormatter

CREDENCIALES = {"email": "ana@example.com", "password": "una-clave-larga"}
JSON = {"Content-Type": "application/json"}


def test_registro_login_y_refresh(client):
    alta = client.post("/auth/register", json=CREDENCIALES)
    assert alta.status_code == 201
    assert alta.json().keys() == {"user_ref", "role"} and alta.json()["role"] == "user"

    login = client.post("/auth/login", json=CREDENCIALES)
    assert login.status_code == 200 and login.json()["token_type"] == "bearer"

    refresh = client.post("/auth/refresh", json={"refresh_token": login.json()["refresh_token"]})
    assert refresh.status_code == 200 and refresh.json()["access_token"]


def test_codigos_de_error(client):
    client.post("/auth/register", json=CREDENCIALES)
    assert client.post("/auth/register", json=CREDENCIALES).status_code == 409
    assert client.post("/auth/login", json=CREDENCIALES | {"password": "otra"}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": "basura"}).status_code == 401
    assert client.post("/auth/register", json=CREDENCIALES | {"email": "mal"}).status_code == 422


def _entrar(client):
    client.post("/auth/register", json=CREDENCIALES)
    return client.post("/auth/login", json=CREDENCIALES).json()["access_token"]


def _reservar(client, token, service_token, **cambios):
    cuerpo = {"email": "nuevo@example.com", "current_password": CREDENCIALES["password"], "profile_version": 3}
    return client.post("/auth/email-changes", json=cuerpo | cambios,
                       headers={"Authorization": f"Bearer {token}", "X-Service-Token": service_token})


def test_reservar_un_correo(client, ctx, service_token):
    token = _entrar(client)
    assert _reservar(client, "basura", service_token()).status_code == 401
    assert _reservar(client, token, service_token(), current_password="otra").status_code == 403
    for version in (-1, 10**60):
        assert _reservar(client, token, service_token(), profile_version=version).status_code == 422
    respuesta = _reservar(client, token, service_token())
    assert respuesta.status_code == 200
    [cambio] = ctx.accounts.find_by_user_ref(ctx.bus.published[0][1].data["user_ref"]).email_changes
    assert (cambio.profile_version, cambio.change_id) == (3, respuesta.json()["change_id"])
    assert _reservar(client, token, service_token()).json() == respuesta.json()  # repetirla no suma otra


def test_la_reserva_cuenta_en_el_limite_de_intentos(client, service_token):
    token = _entrar(client)
    for _ in range(6):
        respuesta = _reservar(client, token, service_token(), current_password="otra-clave-mala")
    assert (respuesta.status_code, respuesta.json()["code"]) == (429, "too_many_attempts")
    assert respuesta.headers["Retry-After"] == str(15 * 60)


def test_solo_perfiles_puede_reservar(client, ctx, service_token):
    token = _entrar(client)
    caducado = service_token(exp=ctx.clock.now() - timedelta(seconds=1))
    ahora = ctx.clock.now()
    for malo in ("", token, service_token(key=ctx.jwt_key), service_token(key="x" * 32), service_token(iss="otro"),
                 service_token(type="access"), caducado,
                 service_token(iat=None), service_token(iat="ayer"),  # sin `iat` no se sabe cuánto vive
                 service_token(exp=ahora + timedelta(days=365)),  # vive más de 60 s
                 service_token(iat=ahora + timedelta(minutes=1), exp=ahora + timedelta(minutes=2))):  # futuro
        respuesta = _reservar(client, token, malo)
        assert (respuesta.status_code, respuesta.json()["code"]) == (401, "invalid_service_token")
    assert _reservar(client, token, service_token(iat=ahora + timedelta(seconds=3))).status_code == 200
    # Y el token de servicio no sirve para actuar como usuario.
    assert _reservar(client, service_token(), service_token()).status_code == 401


def test_los_errores_llevan_codigo(client, monkeypatch):
    client.post("/auth/register", json=CREDENCIALES)
    ocupado = client.post("/auth/register", json=CREDENCIALES)
    assert (ocupado.status_code, ocupado.json()["code"]) == (409, "email_already_registered")

    def conflicto(*_):
        raise ConcurrentUpdate("repítela")

    monkeypatch.setattr(IdentityService, "login", conflicto)
    simultaneo = client.post("/auth/login", json=CREDENCIALES)
    assert (simultaneo.status_code, simultaneo.json()["code"]) == (409, "concurrent_update")


@pytest.mark.parametrize("campo", ["email", "password"])
def test_caracteres_imposibles_de_guardar(client, campo):
    cuerpo = json.dumps(CREDENCIALES | {campo: "\ud800@example.com"})
    for ruta in ("/auth/register", "/auth/login"):
        respuesta = client.post(ruta, content=cuerpo, headers=JSON)
        assert respuesta.status_code == 422 and respuesta.json()["detail"][0]["loc"] == ["body", campo]


def test_un_campo_desconocido_no_se_repite(client):
    respuesta = client.post("/auth/register", json=CREDENCIALES | {"secreto": 1})
    assert respuesta.status_code == 422 and "secreto" not in respuesta.text


def test_errores_del_framework(client, ctx, monkeypatch):
    for metodo, ruta, estado, code in (("GET", "/nada", 404, "not_found"),
                                       ("GET", "/auth/login", 405, "method_not_allowed")):
        respuesta = client.request(metodo, ruta)
        assert (respuesta.status_code, respuesta.json()["code"]) == (estado, code)

    def falla(*_):
        raise RuntimeError("ana@example.com")

    monkeypatch.setattr(ctx.service, "login", falla)
    cid = str(uuid.uuid4())
    sin_relanzar = TestClient(client.app, raise_server_exceptions=False)
    respuesta = sin_relanzar.post("/auth/login", json=CREDENCIALES, headers={"X-Correlation-ID": cid})
    assert (respuesta.status_code, respuesta.json()["code"]) == (500, "internal_error")
    assert respuesta.headers["X-Correlation-ID"] == cid and "ana" not in respuesta.text


def test_documentacion_de_errores(client):
    rutas = client.get("/openapi.json").json()["paths"]
    for estado in ("401", "422"):
        esquema = rutas["/auth/login"]["post"]["responses"][estado]["content"]["application/json"]["schema"]
        assert esquema["$ref"].endswith("/ErrorResponse")


def test_nadie_puede_asignarse_un_rol(client, ctx):
    assert client.post("/auth/register", json=CREDENCIALES | {"role": "admin"}).status_code == 422
    assert ctx.bus.published == []


def test_el_error_de_validacion_no_repite_la_contrasena(client):
    respuesta = client.post("/auth/register", json={"password": "super-secreta-123"})
    assert respuesta.status_code == 422 and "super-secreta-123" not in respuesta.text


def test_el_correlation_id_llega_al_evento(client, ctx):
    cid = str(uuid.uuid4())
    respuesta = client.post("/auth/register", json=CREDENCIALES, headers={"X-Correlation-ID": cid})
    assert respuesta.headers["X-Correlation-ID"] == cid == ctx.bus.published[0][1].correlation_id


def test_correlation_id_invalido_se_sustituye(client):
    respuesta = client.get("/health", headers={"X-Correlation-ID": "no-es-uuid"})
    assert respuesta.status_code == 200
    uuid.UUID(respuesta.headers["X-Correlation-ID"])


def test_arranque_en_memoria():
    env = {"BACKEND": "memory", "JWT_SIGNING_KEY": "k" * 32, "SERVICE_TOKEN_KEY": "s" * 32}
    app = TestClient(build_app(env))
    assert app.get("/health").json() == {"status": "ok"}
    assert app.post("/auth/register", json=CREDENCIALES).status_code == 201
    tokens = app.post("/auth/login", json=CREDENCIALES).json()
    assert tokens["expires_in"] == 15 * 60
    claims = jwt.decode(tokens["refresh_token"], "k" * 32, algorithms=["HS256"], issuer="urbanmove-identity")
    assert claims["exp"] - claims["iat"] == 7 * 24 * 3600

    corta = TestClient(build_app(env | {"ACCESS_TOKEN_TTL_SECONDS": "60"}))
    corta.post("/auth/register", json=CREDENCIALES)
    assert corta.post("/auth/login", json=CREDENCIALES).json()["expires_in"] == 60


def test_arranque_mal_configurado():
    with pytest.raises(ConfigError):
        build_app({})  # sin BACKEND no arranca: en memoria se perderían las cuentas
    aws = {"BACKEND": "aws", "JWT_SIGNING_KEY": "j" * 32, "PSEUDONYM_KEY": "p" * 32, "SERVICE_TOKEN_KEY": "s" * 32}
    for nombre, malo in (("JWT_SIGNING_KEY", None), ("PSEUDONYM_KEY", None), ("SERVICE_TOKEN_KEY", None),
                         ("SERVICE_TOKEN_KEY", "j" * 32),
                         ("SERVICE_TOKEN_KEY", "token-de-servicio-solo-para-desarrollo-local-no-usar-en-aws"),
                         ("ACCESS_TOKEN_TTL_SECONDS", "0"),
                         ("JWT_SIGNING_KEY", "clave-solo-para-desarrollo-local-no-usar-en-aws"),
                         ("PSEUDONYM_KEY", "seudonimos-solo-para-desarrollo-local-no-usar-en-aws"),
                         ("PSEUDONYM_KEY", "corta")):
        env = {k: v for k, v in aws.items() if k != nombre} | ({nombre: malo} if malo else {})
        with pytest.raises(ConfigError):
            build_app(env)


def test_arranque_en_aws(monkeypatch):
    """Contra DynamoDB y SQS de moto: el alta queda en la tabla, con su evento en el outbox."""
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    env = {"BACKEND": "aws", "AWS_REGION": "us-east-1", "RESOURCE_PREFIX": "um-t-",
           "JWT_SIGNING_KEY": "j" * 32, "PSEUDONYM_KEY": "p" * 32, "SERVICE_TOKEN_KEY": "s" * 32}
    with mock_aws():
        dynamodb = boto3.client("dynamodb", region_name="us-east-1")
        crear_tabla(dynamodb, "um-t-identity")
        boto3.client("sqs", region_name="us-east-1").create_queue(QueueName="um-t-identity")
        app = TestClient(build_app(env))  # sin `with`: el consumidor no arranca (moto no admite hilos)
        assert app.post("/auth/register", json=CREDENCIALES).status_code == 201
        assert app.post("/auth/login", json=CREDENCIALES).status_code == 200
        claves = sorted(item["PK"]["S"].split("#")[0] for item in dynamodb.scan(TableName="um-t-identity")["Items"])
        assert claves == ["ACCOUNT", "ATTEMPTS", "EMAIL", "OUTBOX"]


def test_opciones_del_servidor(monkeypatch):
    opciones = {}
    monkeypatch.setenv("BACKEND", "memory")
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kwargs: opciones.update(kwargs))
    main.main()
    assert opciones["log_config"] is None  # los logs pasan por nuestro formateador
    assert isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)
    assert opciones["timeout_graceful_shutdown"] < 30 and opciones["timeout_keep_alive"] > 60


def test_el_consumidor_arranca_y_para_con_la_app():
    """En memoria, la cola es el bus de la factory: un UserDeactivated publicado ahí da de baja la cuenta."""
    reset_memory_bus()
    settings = Settings.from_env({"BACKEND": "memory"})
    with TestClient(build_app({"BACKEND": "memory"})) as app:
        ref = app.post("/auth/register", json=CREDENCIALES).json()["user_ref"]
        build_publisher(settings).publish("domain", new_event("UserDeactivated", "profiles", {"user_ref": ref}))
        limite = time.monotonic() + 5
        while app.post("/auth/login", json=CREDENCIALES).status_code == 200 and time.monotonic() < limite:
            time.sleep(0.05)
        assert app.post("/auth/login", json=CREDENCIALES).status_code == 401
    assert not any(hilo.name == "identity-events" for hilo in threading.enumerate())
    reset_memory_bus()


def test_demasiados_intentos(client):
    client.post("/auth/register", json=CREDENCIALES)
    malas = CREDENCIALES | {"password": "otra-clave-mala"}
    assert {client.post("/auth/login", json=malas).status_code for _ in range(5)} == {401}
    respuesta = client.post("/auth/login", json=CREDENCIALES)
    assert (respuesta.status_code, respuesta.json()["code"]) == (429, "too_many_attempts")
    assert respuesta.headers["Retry-After"] == str(15 * 60)


def test_cerrar_todas_las_sesiones(client, ctx):
    tokens = _entrar_con_tokens(client)
    cabecera = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert client.post("/auth/sessions/revoke").status_code == 401
    assert client.post("/auth/sessions/revoke", headers=cabecera).status_code == 204
    respuesta = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert (respuesta.status_code, respuesta.json()["code"]) == (401, "invalid_token")
    # Un refresh token sin `sv` (firmado con la clave, pero de otra versión del contrato) tampoco vale.
    claims = jwt.decode(tokens["refresh_token"], ctx.jwt_key, algorithms=["HS256"], issuer="urbanmove-identity",
                        options={"verify_exp": False})  # lo firmó el reloj fijo de los tests
    sin_sv = jwt.encode({k: v for k, v in claims.items() if k != "sv"}, ctx.jwt_key, algorithm="HS256")
    assert client.post("/auth/refresh", json={"refresh_token": sin_sv}).status_code == 401


def _entrar_con_tokens(client):
    client.post("/auth/register", json=CREDENCIALES)
    return client.post("/auth/login", json=CREDENCIALES).json()


def test_health_avisa_si_el_consumidor_no_funciona(ctx):

    worker = SimpleNamespace(healthy=True)
    app = TestClient(create_app(ctx.service, ctx.tokens, worker))  # sin `with`: el ciclo de vida no arranca el worker
    assert (app.get("/health").status_code, app.get("/health").json()) == (200, {"status": "ok"})
    worker.healthy = False
    assert (app.get("/health").status_code, app.get("/health").json()) == (503, {"status": "degraded"})
