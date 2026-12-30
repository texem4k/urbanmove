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
                                             InvalidProfile, TooManyAttempts, TooManyEmailChanges,
                                             WrongPassword)
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.logging import set_correlation_id
from urbanmove_shared.ports import Actor, InvalidToken

CLOCK = FixedClock()
CLAVE_SERVICIO = "s" * 32
ANA = Actor("ana", "user", CLOCK.now(), access_token="el-token")


def _cliente(handler):
    client = httpx.Client(base_url="http://identity", transport=httpx.MockTransport(handler))
    return HttpLoginEmail(client, ServiceTokenSigner(CLAVE_SERVICIO, CLOCK))


def test_peticion_que_recibe_identidad():
    recibidas = []
    correlation_id = set_correlation_id()
    respuesta = httpx.Response(200, json={"change_id": "0b7c4b9e-63a4-4a43-9d5e-1f6f3c6d2a10"})
    cliente = _cliente(lambda peticion: recibidas.append(peticion) or respuesta)
    assert cliente.reserve(ANA, "a@example.com", "mi-clave", 3) == "0b7c4b9e-63a4-4a43-9d5e-1f6f3c6d2a10"
    [peticion] = recibidas
    assert (peticion.method, str(peticion.url)) == ("POST", "http://identity/auth/email-changes")
    assert peticion.headers["Authorization"] == "Bearer el-token"
    servicio = jwt.decode(peticion.headers["X-Service-Token"], CLAVE_SERVICIO, algorithms=["HS256"],
                          options={"verify_exp": False})
    ahora = CLOCK.now().timestamp()
    assert servicio == {"iss": "urbanmove-profiles", "type": "service", "iat": ahora, "exp": ahora + 60}
    assert peticion.headers["X-Correlation-ID"] == correlation_id
    assert json.loads(peticion.content) == {"email": "a@example.com", "current_password": "mi-clave",
                                           "profile_version": 3}


@pytest.mark.parametrize("respuesta, error", [
    (httpx.Response(401, json={"code": "invalid_token"}), InvalidToken),
    (httpx.Response(403, json={"code": "wrong_password"}), WrongPassword),
    (httpx.Response(409, json={"code": "email_already_registered"}), EmailUnavailable),
    (httpx.Response(409, json={"code": "concurrent_update"}), ConcurrentUpdate),
    (httpx.Response(422, json={"code": "invalid_email"}), InvalidProfile),
    (httpx.Response(429, json={"code": "too_many_email_changes"}), TooManyEmailChanges),
    (httpx.Response(401, json={"code": "invalid_service_token"}), IdentityUnavailable),  # fallo nuestro
    (httpx.Response(500, text="<html>"), IdentityUnavailable),
    (httpx.Response(301, headers={"Location": "https://identity"}), IdentityUnavailable),
    (httpx.Response(200, json={}), IdentityUnavailable),
    (httpx.Response(200, json={"change_id": "no-es-un-uuid"}), IdentityUnavailable),
    (httpx.Response(200, json={"change_id": 7}), IdentityUnavailable),
    (httpx.Response(204), IdentityUnavailable),
    (httpx.Response(502, json=["raro"]), IdentityUnavailable),
])
def test_traduce_los_errores(respuesta, error):
    with pytest.raises(error):
        _cliente(lambda _: respuesta).reserve(ANA, "a@example.com", None, 0)


@pytest.mark.parametrize("cabeceras, segundos", [({"Retry-After": "900"}, 900), ({}, 60),
                                                  ({"Retry-After": "luego"}, 60), ({"Retry-After": "0"}, 1)])
def test_demasiados_intentos_conserva_la_espera(cabeceras, segundos):
    respuesta = httpx.Response(429, json={"code": "too_many_attempts"}, headers=cabeceras)
    with pytest.raises(TooManyAttempts) as error:
        _cliente(lambda _: respuesta).reserve(ANA, "a@example.com", "mala", 0)
    assert error.value.retry_after == segundos


@pytest.mark.parametrize("fallo", [httpx.ConnectError, httpx.ReadTimeout])
def test_identidad_caida(fallo):
    def handler(request):
        raise fallo("sin respuesta", request=request)

    with pytest.raises(IdentityUnavailable):
        _cliente(handler).reserve(ANA, "a@example.com", None, 0)


def test_si_identidad_se_cuelga_solo_esperan_unas_pocas_llamadas():
    with socket.create_server(("127.0.0.1", 0)) as muda:  # acepta conexiones y nunca contesta
        client = identity_client(f"http://127.0.0.1:{muda.getsockname()[1]}")
        client.timeout = httpx.Timeout(1.0, pool=client.timeout.pool)
        login_email = HttpLoginEmail(client, ServiceTokenSigner(CLAVE_SERVICIO, CLOCK))

        def llamar(_):
            inicio = time.monotonic()
            with pytest.raises(IdentityUnavailable):
                login_email.reserve(ANA, "a@example.com", None, 0)
            return time.monotonic() - inicio

        with ThreadPoolExecutor(MAX_LLAMADAS * 2) as hilos:
            esperas = sorted(hilos.map(llamar, range(MAX_LLAMADAS * 2)))
    assert esperas[MAX_LLAMADAS - 1] < 0.8 <= esperas[MAX_LLAMADAS]
