"""L1 con un Reservas de mentira (`httpx.MockTransport`): la llamada, las respuestas y la configuración."""
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

import handler
from handler import ExpirationFailed, expire_due, run
from urbanmove_shared.adapters.memory.clock import FixedClock, SystemClock
from urbanmove_shared.adapters.memory.metrics import InMemoryMetricsSink
from urbanmove_shared.config import ConfigError
from urbanmove_shared.logging import get_correlation_id
from urbanmove_shared.service_token import (ISSUER_RESERVATION_EXPIRATION, InvalidServiceToken,
                                            ServiceTokenSigner, ServiceTokenVerifier)

CLAVE = "e" * 32
URL = "http://reservations.test"
ENTORNO = {"BACKEND": "memory", "EXPIRATION_TOKEN_KEY": CLAVE, "RESERVATIONS_URL": URL}
ENTORNO_AWS = ENTORNO | {"BACKEND": "aws", "ENVIRONMENT": "dev"}


@pytest.fixture
def clock():
    return FixedClock()


@pytest.fixture
def signer(clock):
    return ServiceTokenSigner(CLAVE, ISSUER_RESERVATION_EXPIRATION, clock)


@pytest.fixture
def reservas():
    """Crea clientes contra un Reservas que contesta con `responder(request)`; guarda las peticiones."""
    clientes = []

    def crear(responder):
        peticiones = []

        def transporte(request):
            peticiones.append(request)
            return responder(request)
        clientes.append(httpx.Client(base_url=URL, transport=httpx.MockTransport(transporte)))
        return clientes[-1], peticiones
    yield crear
    for cliente in clientes:
        cliente.close()


@pytest.fixture
def construir():
    """`handler.build`, cerrando después los clientes que crea."""
    clientes, build = [], handler.build  # el real, aunque un test sustituya después `handler.build`

    def crear(entorno):
        dependencias = build(entorno)
        clientes.append(dependencias[0])
        return dependencias
    yield crear
    for cliente in clientes:
        cliente.close()


def test_llama_a_reservas_con_el_token_de_l1(reservas, signer, clock):
    client, peticiones = reservas(lambda r: httpx.Response(200, json={"expired": 3}))

    assert expire_due(client, signer) == 3

    [peticion] = peticiones
    assert (peticion.method, str(peticion.url), peticion.content) == ("POST", f"{URL}/reservations/expire-due", b"")
    assert handler.CORRELATION_HEADER not in peticion.headers
    # Lo acepta el verificador que usa Reservas, con el mismo emisor.
    ServiceTokenVerifier(CLAVE, ISSUER_RESERVATION_EXPIRATION, clock).verify(peticion.headers["X-Service-Token"])


def test_envia_el_correlation_id_con_la_cabecera_que_lee_reservas(reservas, signer):
    from urbanmove_shared.middleware import CORRELATION_HEADER  # en el handler no: arrastraría starlette
    assert handler.CORRELATION_HEADER == CORRELATION_HEADER
    client, peticiones = reservas(lambda r: httpx.Response(200, json={"expired": 0}))
    cid = str(uuid.uuid4())

    expire_due(client, signer, cid)

    assert peticiones[0].headers[CORRELATION_HEADER] == cid


def test_firma_un_token_nuevo_en_cada_llamada(reservas, signer, clock):
    client, peticiones = reservas(lambda r: httpx.Response(200, json={"expired": 0}))
    expire_due(client, signer)
    clock.advance(timedelta(seconds=61))  # el primero ya habría caducado
    expire_due(client, signer)

    ServiceTokenVerifier(CLAVE, ISSUER_RESERVATION_EXPIRATION, clock).verify(peticiones[1].headers["X-Service-Token"])
    with pytest.raises(InvalidServiceToken):
        ServiceTokenVerifier(CLAVE, ISSUER_RESERVATION_EXPIRATION, clock).verify(peticiones[0].headers["X-Service-Token"])


@pytest.mark.parametrize("respuesta", [
    httpx.Response(401, json={"detail": "token de servicio no válido", "code": "invalid_service_token"}),
    httpx.Response(500, json={"expired": 3}),
    httpx.Response(302, headers={"Location": "http://otro.test/reservations/expire-due"}),
    httpx.Response(200, text="no es JSON"),
    httpx.Response(200, json=[3]),
    httpx.Response(200, json={}),
    httpx.Response(200, json={"expired": -1}),
    httpx.Response(200, json={"expired": True}),
    httpx.Response(200, json={"expired": "3"}),
    httpx.Response(200, json={"expired": 3.0}),
    httpx.Response(200, json={"expired": None}),
    httpx.Response(200, content=b"[" * 800 + b"]" * 800),  # anidado: RecursionError al leerlo
    httpx.Response(200, json={"expired": 1, "relleno": "x" * handler.MAX_BYTES}),
], ids=["401", "500", "redireccion", "no_json", "lista", "sin_expired", "negativo", "bool", "texto", "float",
        "nulo", "anidado", "demasiado_grande"])
def test_una_respuesta_inesperada_es_un_fallo(reservas, signer, respuesta):
    client, peticiones = reservas(lambda r: respuesta)

    with pytest.raises(ExpirationFailed) as error:
        expire_due(client, signer)

    assert len(peticiones) == 1  # ni reintenta ni sigue la redirección
    assert peticiones[0].headers["X-Service-Token"] not in str(error.value)


def test_un_json_muy_anidado_no_escapa_como_recursionerror(reservas, signer, monkeypatch):
    # Con el límite de tamaño no cabe uno lo bastante anidado para el intérprete: se comprueba el `except`.
    monkeypatch.setattr(handler, "MAX_BYTES", 10**6)
    client, _ = reservas(lambda r: httpx.Response(200, content=b"[" * 200_000 + b"]" * 200_000))
    with pytest.raises(ExpirationFailed, match="no trae"):
        expire_due(client, signer)


@pytest.mark.parametrize("fallo", [httpx.ConnectError("sin conexión"), httpx.ReadTimeout("tarda")],
                         ids=["conexion", "timeout"])
def test_si_reservas_no_responde_es_un_fallo(reservas, signer, fallo):
    def responder(request):
        raise fallo
    client, _ = reservas(responder)

    with pytest.raises(ExpirationFailed, match=type(fallo).__name__):
        expire_due(client, signer)


def a_trozos(*trozos):
    """Respuesta 200 que llega en varios trozos."""
    return lambda r: httpx.Response(200, content=iter(trozos))


def reloj_que_avanza(segundos_por_lectura):
    """Reloj monótono de mentira: cada lectura suma `segundos_por_lectura`."""
    ahora = [0.0]

    def leer():
        ahora[0] += segundos_por_lectura
        return ahora[0]
    return leer


def test_una_respuesta_valida_en_varios_trozos_se_lee_entera(reservas, signer):
    client, _ = reservas(a_trozos(b'{"expi', b'red": ', b"4}"))
    assert expire_due(client, signer, reloj=reloj_que_avanza(1)) == 4


def test_una_respuesta_a_goteo_se_corta_al_acabar_el_plazo_total(reservas, signer):
    # Cada trozo llega dentro del timeout de lectura, pero entre todos pasan del plazo total.
    client, _ = reservas(a_trozos(b'{"expi', b'red": ', b"4}"))
    with pytest.raises(ExpirationFailed, match="tardó"):
        expire_due(client, signer, reloj=reloj_que_avanza(handler.PLAZO_TOTAL_SEGUNDOS / 2))


def test_run_emite_la_metrica_tambien_con_cero(reservas, signer):
    metricas = InMemoryMetricsSink()
    for caducadas in (2, 0):
        client, _ = reservas(lambda r, n=caducadas: httpx.Response(200, json={"expired": n}))
        assert run(client, signer, metricas) == {"expired": caducadas}
    assert metricas.values("ReservationsExpired") == [2.0, 0.0]


def test_run_no_oculta_el_fallo_ni_emite_la_metrica(reservas, signer):
    metricas = InMemoryMetricsSink()
    client, _ = reservas(lambda r: httpx.Response(503))
    with pytest.raises(ExpirationFailed):
        run(client, signer, metricas)
    assert metricas.metrics == []


def test_el_cuerpo_de_la_respuesta_no_aparece_en_el_error(reservas, signer):
    secreto = "dato-que-no-debe-salir"
    client, _ = reservas(lambda r: httpx.Response(200, content=json.dumps({"otro": secreto}).encode()))
    with pytest.raises(ExpirationFailed) as error:
        expire_due(client, signer)
    assert secreto not in str(error.value)


# --- Configuración ---

def test_build_con_la_configuracion_minima(construir):
    client, signer, _ = construir(ENTORNO)
    assert client.base_url == httpx.URL(URL) and client.timeout == handler.TIMEOUTS
    assert client.follow_redirects is False
    # Sin conexiones guardadas entre ejecuciones.
    assert client._transport._pool._max_keepalive_connections == 0
    # Firma con el reloj real, así que se verifica con el reloj real.
    ServiceTokenVerifier(CLAVE, ISSUER_RESERVATION_EXPIRATION, SystemClock()).verify(signer.sign())


@pytest.mark.parametrize("url, llamada", [
    (URL, f"{URL}/reservations/expire-due"),
    (f"{URL}/", f"{URL}/reservations/expire-due"),
    ("https://reservations.test:8443", "https://reservations.test:8443/reservations/expire-due"),
])
def test_build_acepta_la_url_del_balanceador(construir, url, llamada):
    client, _, _ = construir(ENTORNO | {"RESERVATIONS_URL": url})
    assert str(client.build_request("POST", handler.RUTA).url) == llamada


@pytest.mark.parametrize("cambios, mensaje", [
    ({"BACKEND": None}, "BACKEND"),
    ({"RESERVATIONS_URL": None}, "RESERVATIONS_URL"),
    ({"RESERVATIONS_URL": "reservations.test"}, "RESERVATIONS_URL"),
    ({"RESERVATIONS_URL": "ftp://reservations.test"}, "RESERVATIONS_URL"),
    ({"RESERVATIONS_URL": "http://"}, "RESERVATIONS_URL"),
    ({"RESERVATIONS_URL": f"{URL}/reservations"}, "RESERVATIONS_URL"),
    ({"RESERVATIONS_URL": f"{URL}/?x=1"}, "RESERVATIONS_URL"),
    ({"EXPIRATION_TOKEN_KEY": None}, "EXPIRATION_TOKEN_KEY"),
    ({"EXPIRATION_TOKEN_KEY": "corta"}, "EXPIRATION_TOKEN_KEY"),
    ({"BACKEND": "aws", "ENVIRONMENT": "dev",
      "EXPIRATION_TOKEN_KEY": "expiracion-solo-para-desarrollo-local-no-usar-en-aws"}, "EXPIRATION_TOKEN_KEY"),
    ({"BACKEND": "aws"}, "ENVIRONMENT"),
], ids=["sin_backend", "sin_url", "url_sin_esquema", "url_ftp", "url_sin_host", "url_con_ruta",
        "url_con_parametros", "sin_clave", "clave_corta", "clave_de_ejemplo_en_aws", "aws_sin_environment"])
def test_build_rechaza_una_configuracion_incorrecta(construir, cambios, mensaje):
    entorno = {k: v for k, v in (ENTORNO | cambios).items() if v is not None}
    with pytest.raises(ConfigError, match=mensaje) as error:
        construir(entorno)
    assert CLAVE not in str(error.value)


def test_con_aws_emite_la_metrica_emf_documentada(construir, reservas, capsys):
    _, signer, metricas = construir(ENTORNO_AWS)
    client, _ = reservas(lambda r: httpx.Response(200, json={"expired": 3}))

    run(client, signer, metricas)

    [emf] = [json.loads(linea) for linea in capsys.readouterr().out.splitlines() if '"_aws"' in linea]
    [definicion] = emf["_aws"]["CloudWatchMetrics"]
    assert definicion["Namespace"] == "UrbanMove"
    assert definicion["Metrics"] == [{"Name": "ReservationsExpired", "Unit": "Count"}]
    assert sorted(definicion["Dimensions"][0]) == ["environment", "service"]
    assert (emf["service"], emf["environment"], emf["ReservationsExpired"]) == ("reservation-expiration", "dev", 3)


# --- Punto de entrada ---

@pytest.fixture
def sin_dependencias(monkeypatch):
    monkeypatch.setattr(handler, "_DEPENDENCIAS", None)
    for variable in ("BACKEND", "ENVIRONMENT", "EXPIRATION_TOKEN_KEY", "RESERVATIONS_URL"):
        monkeypatch.delenv(variable, raising=False)


def test_lambda_handler_crea_las_dependencias_una_vez_y_usa_el_id_de_la_ejecucion(
        sin_dependencias, reservas, monkeypatch):
    creadas, metricas, cids = [], InMemoryMetricsSink(), []

    def responder(request):
        cids.append((request.headers.get(handler.CORRELATION_HEADER), get_correlation_id()))
        return httpx.Response(200, json={"expired": 1})

    def build(env):
        creadas.append(env)
        client, _ = reservas(responder)
        return client, ServiceTokenSigner(CLAVE, ISSUER_RESERVATION_EXPIRATION, FixedClock()), metricas
    monkeypatch.setattr(handler, "build", build)
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]

    for request_id in ids:
        assert handler.lambda_handler({}, SimpleNamespace(aws_request_id=request_id)) == {"expired": 1}

    assert len(creadas) == 1 and metricas.values("ReservationsExpired") == [1.0, 1.0]
    assert cids == [(i, i) for i in ids]  # en la cabecera y en los logs de esa ejecución


def test_lambda_handler_reintenta_la_configuracion_y_funciona_al_corregirla(
        sin_dependencias, monkeypatch, construir):
    monkeypatch.setenv("BACKEND", "memory")
    for _ in range(2):
        with pytest.raises(ConfigError):
            handler.lambda_handler({}, None)
    assert handler._DEPENDENCIAS is None

    for variable, valor in ENTORNO.items():
        monkeypatch.setenv(variable, valor)
    monkeypatch.setattr(handler, "build", construir)
    monkeypatch.setattr(handler, "run", lambda *dependencias, correlation_id: {"expired": 0})
    assert handler.lambda_handler({}, None) == {"expired": 0}
    assert handler._DEPENDENCIAS is not None
