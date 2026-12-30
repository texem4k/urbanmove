"""Tests de la API y del arranque."""
import json
import logging
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from services.profiles import main
from services.profiles.api import create_app
from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, IdentityUnavailable,
                                             TooManyAttempts, TooManyEmailChanges, WrongPassword)
from services.profiles.main import build_app
from services.profiles.tests.conftest import CLAVE_JWT
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.config import ConfigError
from urbanmove_shared.logging import JsonFormatter

DATOS = {"full_name": "Ana Pérez", "email": "ana@example.com", "phone": "+34600111222"}


def test_ciclo_completo(client, auth):
    alta = client.put("/profiles/ana", json=DATOS, headers=auth())
    assert alta.status_code == 200 and alta.json().items() >= DATOS.items()
    assert client.get("/profiles/ana", headers=auth()).json() == alta.json()
    assert client.delete("/profiles/ana", headers=auth()).status_code == 204
    assert client.delete("/profiles/ana", headers=auth()).status_code == 204
    assert client.get("/profiles/ana", headers=auth()).status_code == 410


def test_perfil_recien_creado_esta_vacio(client, ctx, auth):
    assert client.get("/profiles/ana", headers=auth()).status_code == 404
    ctx.service.create_empty("ana")
    respuesta = client.get("/profiles/ana", headers=auth())
    assert respuesta.status_code == 200 and respuesta.json()["full_name"] is None


def test_tokens_rechazados(client, ctx, auth):
    ctx.service.create_empty("ana")
    malos = [{}, {"Authorization": "Bearer basura"}, auth(key="x" * 32), auth(type="refresh"), auth(iss="otro"),
             auth(exp=ctx.clock.now() - timedelta(seconds=1))]
    for cabecera in malos:
        respuesta = client.get("/profiles/ana", headers=cabecera)
        assert respuesta.status_code == 401 and respuesta.headers["WWW-Authenticate"] == "Bearer"


def test_baja_con_un_login_antiguo(client, ctx, auth):
    client.put("/profiles/ana", json=DATOS, headers=auth())
    viejo = auth(auth_time=int((ctx.clock.now() - timedelta(minutes=6)).timestamp()))
    respuesta = client.delete("/profiles/ana", headers=viejo)
    assert (respuesta.status_code, respuesta.json()["code"]) == (403, "recent_login_required")


def test_perfil_ajeno(client, auth):
    client.put("/profiles/ana", json=DATOS, headers=auth())
    for metodo, cuerpo in (("GET", None), ("PUT", DATOS | {"full_name": "Eva"}), ("DELETE", None)):
        assert client.request(metodo, "/profiles/ana", json=cuerpo, headers=auth("eva")).status_code == 403
    assert client.get("/profiles/ana", headers=auth()).json()["full_name"] == "Ana Pérez"
    assert client.get("/profiles/ana", headers=auth("jefa", "admin")).status_code == 200


def test_los_errores_no_repiten_datos_personales(client, auth):
    for cuerpo in ({"full_name": "Ana Pérez"}, DATOS | {"email": "correo-malo"}, DATOS | {"dni": "12345678Z"}):
        respuesta = client.put("/profiles/ana", json=cuerpo, headers=auth())
        assert respuesta.status_code == 422
        assert not any(dato in respuesta.text for dato in ("Pérez", "correo-malo", "12345678Z"))


@pytest.mark.parametrize("campo", ["full_name", "email", "phone", "current_password"])
def test_caracteres_imposibles_de_guardar(client, auth, campo):
    cuerpo = json.dumps(DATOS | {campo: "\ud800"})
    respuesta = client.put("/profiles/ana", content=cuerpo, headers=auth() | {"Content-Type": "application/json"})
    assert respuesta.status_code == 422 and respuesta.json()["detail"][0]["loc"] == ["body", campo]


def test_errores_del_framework(client):
    respuesta = client.get("/nada")
    assert (respuesta.status_code, respuesta.json()["code"]) == (404, "not_found")


def test_peticion_demasiado_grande(client, auth):
    respuesta = client.put("/profiles/ana", content=b"x" * 17_000, headers=auth())
    assert (respuesta.status_code, respuesta.json()["code"]) == (413, "body_too_large")


def test_cambio_de_correo(client, ctx, auth):
    client.put("/profiles/ana", json=DATOS | {"current_password": "mi-clave"}, headers=auth())
    assert ctx.login_email.calls[0][1:] == ("ana@example.com", "mi-clave", 0)
    for error, estado in ((EmailUnavailable, 409), (ConcurrentUpdate, 409), (WrongPassword, 403),
                          (TooManyEmailChanges, 429), (IdentityUnavailable, 503)):
        ctx.login_email.error = error("no")
        respuesta = client.put("/profiles/ana", json=DATOS | {"email": "nuevo@example.com"}, headers=auth())
        assert (respuesta.status_code, respuesta.json()["code"]) == (estado, error.code)
    ctx.login_email.error = TooManyAttempts("no", 900)
    respuesta = client.put("/profiles/ana", json=DATOS | {"email": "nuevo@example.com"}, headers=auth())
    assert (respuesta.status_code, respuesta.json()["code"]) == (429, "too_many_attempts")
    assert respuesta.headers["Retry-After"] == "900"


def test_el_correlation_id_llega_al_evento(client, ctx, auth):
    cid = str(uuid.uuid4())
    respuesta = client.put("/profiles/ana", json=DATOS, headers=auth() | {"X-Correlation-ID": cid})
    assert respuesta.headers["X-Correlation-ID"] == cid == ctx.bus.published[0][1].correlation_id


def test_arranque(ctx, auth):
    env = {"BACKEND": "memory", "JWT_SIGNING_KEY": "k" * 32, "SERVICE_TOKEN_KEY": "s" * 32,
           "IDENTITY_URL": "http://127.0.0.1:1"}
    app = TestClient(build_app(env))
    assert app.get("/health").json() == {"status": "ok"}
    valido = auth(key="k" * 32, exp=4102444800)  # año 2100
    assert app.get("/profiles/ana", headers=valido).status_code == 404  # token aceptado, perfil inexistente
    assert app.put("/profiles/ana", json=DATOS, headers=valido).status_code == 503  # nadie escucha en esa URL
    for falta in env:
        with pytest.raises(ConfigError):
            build_app({nombre: valor for nombre, valor in env.items() if nombre != falta})
    with pytest.raises(ConfigError):  # la clave pública de .env.example no vale en AWS
        build_app(env | {"BACKEND": "aws", "JWT_SIGNING_KEY": "clave-solo-para-desarrollo-local-no-usar-en-aws"})
    for mala in ("k" * 32, "token-de-servicio-solo-para-desarrollo-local-no-usar-en-aws"):
        with pytest.raises(ConfigError):  # la de servicio debe ser propia, y distinta de la de los tokens
            build_app(env | {"BACKEND": "aws", "SERVICE_TOKEN_KEY": mala})


def test_arranque_en_aws(monkeypatch, auth):
    """Contra DynamoDB y SQS de moto: el perfil queda en la tabla, con su evento en el outbox."""
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(variable, "test")
    env = {"BACKEND": "aws", "AWS_REGION": "us-east-1", "RESOURCE_PREFIX": "um-t-", "JWT_SIGNING_KEY": "k" * 32,
           "SERVICE_TOKEN_KEY": "s" * 32,
           "IDENTITY_URL": "http://127.0.0.1:1"}
    with mock_aws():
        dynamodb = boto3.client("dynamodb", region_name="us-east-1")
        dynamodb.create_table(TableName="um-t-profiles", BillingMode="PAY_PER_REQUEST",
                              AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK")],
                              KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                                         {"AttributeName": "SK", "KeyType": "RANGE"}])
        boto3.client("sqs", region_name="us-east-1").create_queue(QueueName="um-t-profiles")
        app = TestClient(build_app(env))  # sin `with`: el consumidor no arranca (moto no admite hilos)
        valido = auth(key="k" * 32, exp=4102444800, auth_time=int(time.time()))  # el servicio usa la hora real
        assert app.put("/profiles/ana", json=DATOS, headers=valido).status_code == 503  # Identidad no responde
        assert app.delete("/profiles/ana", headers=valido).status_code == 204
        claves = sorted(item["PK"]["S"].split("#")[0] for item in dynamodb.scan(TableName="um-t-profiles")["Items"])
        assert claves == ["OUTBOX", "PROFILE"]


def test_opciones_del_servidor(monkeypatch):
    opciones = {}
    for nombre, valor in (("BACKEND", "memory"), ("JWT_SIGNING_KEY", "k" * 32), ("SERVICE_TOKEN_KEY", "s" * 32),
                          ("IDENTITY_URL", "http://identity")):
        monkeypatch.setenv(nombre, valor)
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kwargs: opciones.update(kwargs))
    main.main()
    assert opciones["log_config"] is None  # los logs pasan por nuestro formateador
    assert isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)
    assert opciones["timeout_graceful_shutdown"] < 30 and opciones["timeout_keep_alive"] > 60


def test_health_avisa_si_el_consumidor_no_funciona(ctx):
    worker = SimpleNamespace(healthy=True)
    app = TestClient(create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock), worker))  # sin `with`: no arranca
    assert (app.get("/health").status_code, app.get("/health").json()) == (200, {"status": "ok"})
    worker.healthy = False
    assert (app.get("/health").status_code, app.get("/health").json()) == (503, {"status": "degraded"})


@pytest.mark.parametrize("ref", ["a" * 65, "a" * 3000, "ana%20p", "ana.p"])
def test_un_user_ref_imposible_da_404(client, auth, ref):
    respuesta = client.get(f"/profiles/{ref}", headers=auth(role="admin", user_ref="jefa"))
    assert (respuesta.status_code, respuesta.json()["code"]) == (404, "profile_not_found")
