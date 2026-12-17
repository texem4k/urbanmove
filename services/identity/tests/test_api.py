"""Tests de la API y del arranque."""
import uuid

import pytest
from fastapi.testclient import TestClient

from services.identity.main import build_app

CREDENCIALES = {"email": "ana@example.com", "password": "una-clave-larga"}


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


def test_cambio_de_correo(client):
    client.post("/auth/register", json=CREDENCIALES)
    token = client.post("/auth/login", json=CREDENCIALES).json()["access_token"]
    cuerpo = {"email": "nuevo@example.com", "current_password": CREDENCIALES["password"]}
    auth = {"Authorization": f"Bearer {token}"}
    assert client.put("/auth/email", json=cuerpo).status_code == 401
    assert client.put("/auth/email", json=cuerpo | {"current_password": "otra"}, headers=auth).status_code == 403
    assert client.put("/auth/email", json=cuerpo, headers=auth).status_code == 204
    assert client.post("/auth/login", json=CREDENCIALES).status_code == 401
    assert client.post("/auth/login", json=CREDENCIALES | {"email": cuerpo["email"]}).status_code == 200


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
    app = TestClient(build_app({}))
    assert app.get("/health").json() == {"status": "ok"}
    assert app.post("/auth/register", json=CREDENCIALES).status_code == 201


def test_arranque_aws_falla_claro():
    with pytest.raises(NotImplementedError):
        build_app({"BACKEND": "aws"})
