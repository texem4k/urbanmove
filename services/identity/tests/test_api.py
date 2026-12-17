"""Tests de la API y del arranque."""
import json
import logging
import uuid
from datetime import timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from services.identity import main
from services.identity.domain.errors import ConcurrentUpdate
from services.identity.domain.service import IdentityService
from services.identity.main import build_app
from urbanmove_shared.config import ConfigError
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
    return client.put(f"/auth/email-changes/{uuid.uuid4()}", json=cuerpo | cambios,
                      headers={"Authorization": f"Bearer {token}", "X-Service-Token": service_token})


def test_reservar_un_correo(client, ctx, service_token):
    token = _entrar(client)
    assert _reservar(client, "basura", service_token()).status_code == 401
    assert _reservar(client, token, service_token(), current_password="otra").status_code == 403
    for version in (-1, 10**60):
        assert _reservar(client, token, service_token(), profile_version=version).status_code == 422
    assert _reservar(client, token, service_token()).status_code == 204
    [cambio] = ctx.accounts.find_by_user_ref(ctx.bus.published[0][1].data["user_ref"]).email_changes
    assert cambio.profile_version == 3


def test_solo_perfiles_puede_reservar(client, ctx, service_token):
    token = _entrar(client)
    caducado = service_token(exp=ctx.clock.now() - timedelta(seconds=1))
    for malo in ("", token, service_token(key="x" * 32), service_token(iss="otro"), service_token(type="access"),
                 caducado):
        respuesta = _reservar(client, token, malo)
        assert (respuesta.status_code, respuesta.json()["code"]) == (401, "invalid_token")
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
    env = {"BACKEND": "memory", "JWT_SIGNING_KEY": "k" * 32}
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
    with pytest.raises(NotImplementedError):
        build_app({"BACKEND": "aws"})


def test_opciones_del_servidor(monkeypatch):
    opciones = {}
    monkeypatch.setenv("BACKEND", "memory")
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kwargs: opciones.update(kwargs))
    main.main()
    assert opciones["log_config"] is None  # los logs pasan por nuestro formateador
    assert isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)
    assert opciones["timeout_graceful_shutdown"] < 30 and opciones["timeout_keep_alive"] > 60
