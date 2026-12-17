"""Tests del cliente HTTP de Identidad, sin red."""
import json

import httpx
import pytest

from services.profiles.adapters.http_identity import HttpLoginEmail
from services.profiles.domain.errors import (EmailUnavailable, IdentityUnavailable, InvalidProfile,
                                             NotAuthenticated, WrongPassword)
from services.profiles.domain.model import Actor
from urbanmove_shared.logging import set_correlation_id

ANA = Actor("ana", "user", access_token="el-token")


def _cliente(handler):
    return HttpLoginEmail(httpx.Client(base_url="http://identity", transport=httpx.MockTransport(handler)))


def test_peticion_que_recibe_identidad():
    recibidas = []
    correlation_id = set_correlation_id()
    cliente = _cliente(lambda peticion: recibidas.append(peticion) or httpx.Response(204))
    cliente.change(ANA, "a@example.com", "mi-clave")
    [peticion] = recibidas
    assert (peticion.method, str(peticion.url)) == ("PUT", "http://identity/auth/email")
    assert peticion.headers["Authorization"] == "Bearer el-token"
    assert peticion.headers["X-Correlation-ID"] == correlation_id
    assert json.loads(peticion.content) == {"email": "a@example.com", "current_password": "mi-clave"}


@pytest.mark.parametrize("estado, error", [
    (401, NotAuthenticated), (403, WrongPassword), (409, EmailUnavailable), (422, InvalidProfile),
    (500, IdentityUnavailable), (302, IdentityUnavailable),
])
def test_traduce_los_errores(estado, error):
    with pytest.raises(error):
        _cliente(lambda _: httpx.Response(estado)).change(ANA, "a@example.com", None)


@pytest.mark.parametrize("fallo", [httpx.ConnectError, httpx.ReadTimeout])
def test_identidad_caida(fallo):
    def handler(request):
        raise fallo("sin respuesta", request=request)

    with pytest.raises(IdentityUnavailable):
        _cliente(handler).change(ANA, "a@example.com", None)
