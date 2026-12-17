"""Tests de la API y del arranque."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from services.profiles.domain.errors import EmailUnavailable, IdentityUnavailable, WrongPassword
from services.profiles.main import build_app
from urbanmove_shared.config import ConfigError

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


def test_perfil_ajeno(client, auth):
    client.put("/profiles/ana", json=DATOS, headers=auth())
    assert client.get("/profiles/ana", headers=auth("eva")).status_code == 403
    assert client.get("/profiles/ana", headers=auth("jefa", "admin")).status_code == 200


def test_los_errores_no_repiten_datos_personales(client, auth):
    for cuerpo in ({"full_name": "Ana Pérez"}, DATOS | {"email": "correo-malo"}, DATOS | {"dni": "12345678Z"}):
        respuesta = client.put("/profiles/ana", json=cuerpo, headers=auth())
        assert respuesta.status_code == 422
        assert not any(dato in respuesta.text for dato in ("Pérez", "correo-malo", "12345678Z"))


def test_cambio_de_correo(client, ctx, auth):
    client.put("/profiles/ana", json=DATOS | {"current_password": "mi-clave"}, headers=auth())
    assert ctx.login_email.calls == [("ana", "ana@example.com", "mi-clave")]
    for error, estado in ((EmailUnavailable, 409), (WrongPassword, 403), (IdentityUnavailable, 503)):
        ctx.login_email.error = error("no")
        respuesta = client.put("/profiles/ana", json=DATOS | {"email": "nuevo@example.com"}, headers=auth())
        assert respuesta.status_code == estado


def test_el_correlation_id_llega_al_evento(client, ctx, auth):
    cid = str(uuid.uuid4())
    respuesta = client.put("/profiles/ana", json=DATOS, headers=auth() | {"X-Correlation-ID": cid})
    assert respuesta.headers["X-Correlation-ID"] == cid == ctx.bus.published[0][1].correlation_id


def test_arranque():
    env = {"JWT_SIGNING_KEY": "j" * 32, "IDENTITY_URL": "http://identity"}
    assert TestClient(build_app(env)).get("/health").json() == {"status": "ok"}
    for falta in env:
        with pytest.raises(ConfigError):
            build_app({nombre: valor for nombre, valor in env.items() if nombre != falta})
    with pytest.raises(NotImplementedError):
        build_app({"BACKEND": "aws"})
