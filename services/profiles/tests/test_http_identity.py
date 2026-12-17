"""Tests del cliente HTTP de Identidad, sin red."""
import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import jwt
import pytest

from services.profiles.adapters.http_identity import MAX_LLAMADAS, HttpLoginEmail, identity_client
from services.profiles.adapters.service_token import ServiceTokenSigner
from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, IdentityUnavailable,
                                             InvalidProfile, NotAuthenticated, TooManyEmailChanges,
                                             WrongPassword)
from services.profiles.domain.model import Actor
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.logging import set_correlation_id

CLOCK = FixedClock()
CLAVE = "j" * 32
ANA = Actor("ana", "user", CLOCK.now(), access_token="el-token")


def _cliente(handler):
    client = httpx.Client(base_url="http://identity", transport=httpx.MockTransport(handler))
    return HttpLoginEmail(client, ServiceTokenSigner(CLAVE, CLOCK))


def test_peticion_que_recibe_identidad():
    recibidas = []
    correlation_id = set_correlation_id()
    cliente = _cliente(lambda peticion: recibidas.append(peticion) or httpx.Response(204))
    cliente.reserve(ANA, "un-id", "a@example.com", "mi-clave", 3)
    [peticion] = recibidas
    assert (peticion.method, str(peticion.url)) == ("PUT", "http://identity/auth/email-changes/un-id")
    assert peticion.headers["Authorization"] == "Bearer el-token"
    servicio = jwt.decode(peticion.headers["X-Service-Token"], CLAVE, algorithms=["HS256"],
                          options={"verify_exp": False})
    assert servicio == {"iss": "urbanmove-profiles", "type": "service", "exp": CLOCK.now().timestamp() + 60}
    assert peticion.headers["X-Correlation-ID"] == correlation_id
    assert json.loads(peticion.content) == {"email": "a@example.com", "current_password": "mi-clave",
                                           "profile_version": 3}


@pytest.mark.parametrize("respuesta, error", [
    (httpx.Response(401, json={"code": "invalid_token"}), NotAuthenticated),
    (httpx.Response(403, json={"code": "wrong_password"}), WrongPassword),
    (httpx.Response(409, json={"code": "email_already_registered"}), EmailUnavailable),
    (httpx.Response(409, json={"code": "concurrent_update"}), ConcurrentUpdate),
    (httpx.Response(422, json={"code": "invalid_email"}), InvalidProfile),
    (httpx.Response(429, json={"code": "too_many_email_changes"}), TooManyEmailChanges),
    (httpx.Response(500, text="<html>"), IdentityUnavailable),
    (httpx.Response(301, headers={"Location": "https://identity"}), IdentityUnavailable),
    (httpx.Response(200, json={}), IdentityUnavailable),
    (httpx.Response(502, json=["raro"]), IdentityUnavailable),
])
def test_traduce_los_errores(respuesta, error):
    with pytest.raises(error):
        _cliente(lambda _: respuesta).reserve(ANA, "un-id", "a@example.com", None, 0)


@pytest.mark.parametrize("fallo", [httpx.ConnectError, httpx.ReadTimeout])
def test_identidad_caida(fallo):
    def handler(request):
        raise fallo("sin respuesta", request=request)

    with pytest.raises(IdentityUnavailable):
        _cliente(handler).reserve(ANA, "un-id", "a@example.com", None, 0)


def test_si_identidad_se_cuelga_solo_esperan_unas_pocas_llamadas():
    with socket.create_server(("127.0.0.1", 0)) as muda:  # acepta conexiones y nunca contesta
        client = identity_client(f"http://127.0.0.1:{muda.getsockname()[1]}")
        client.timeout = httpx.Timeout(1.0, pool=client.timeout.pool)
        login_email = HttpLoginEmail(client, ServiceTokenSigner(CLAVE, CLOCK))

        def llamar(_):
            inicio = time.monotonic()
            with pytest.raises(IdentityUnavailable):
                login_email.reserve(ANA, "un-id", "a@example.com", None, 0)
            return time.monotonic() - inicio

        with ThreadPoolExecutor(MAX_LLAMADAS * 2) as hilos:
            esperas = sorted(hilos.map(llamar, range(MAX_LLAMADAS * 2)))
    assert esperas[MAX_LLAMADAS - 1] < 0.8 <= esperas[MAX_LLAMADAS]
