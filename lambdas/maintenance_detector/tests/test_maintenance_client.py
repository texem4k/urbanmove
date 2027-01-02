"""El cliente HTTP contra un servidor de verdad que responde lo que pida cada test."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from detector import AlreadyRequested, Aviso, MaintenanceUnavailable
from maintenance_client import HttpMaintenance, MaintenanceRejected
from urbanmove_shared.logging import set_correlation_id

AVISO = Aviso("v1", "bike", "z1", "BREAKDOWN", "2026-01-01T00:00:00Z", "Incidencia 7 (BLOCKED)")


@pytest.fixture
def servidor():
    recibidas = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
            recibidas.append((self.path, dict(self.headers), json.loads(cuerpo)))
            estado, cabeceras, respuesta = http.respuesta
            self.send_response(estado)
            for nombre, valor in cabeceras.items():
                self.send_header(nombre, valor)
            self.end_headers()
            self.wfile.write(respuesta)

        do_GET = do_POST

        def log_message(self, *_):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    http.recibidas, http.respuesta = recibidas, (201, {}, b'{"order_id": "o1"}')
    http.url = f"http://127.0.0.1:{http.server_port}"
    hilo = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01})
    hilo.start()
    yield http
    http.shutdown()
    hilo.join()
    http.server_close()


def cliente(url, **cambios):
    return HttpMaintenance(url, lambda: {"X-Service-Token": "t0k3n"}, **cambios)


def test_abrir_una_orden(servidor):
    correlation_id = set_correlation_id()
    assert cliente(servidor.url + "/").open_order(AVISO) is True
    [(ruta, cabeceras, cuerpo)] = servidor.recibidas
    assert ruta == "/maintenance/orders"
    assert cuerpo == {"vehicle_id": "v1", "vehicle_type": "bike", "zone_id": "z1", "reason": "BREAKDOWN",
                      "description": "Incidencia 7 (BLOCKED)", "detected_at": "2026-01-01T00:00:00Z"}
    assert {k.lower(): v for k, v in cabeceras.items()}.items() >= {
        "x-service-token": "t0k3n", "x-correlation-id": correlation_id, "content-type": "application/json"}.items()


def test_el_vehiculo_ya_tenia_una_orden_abierta(servidor):
    servidor.respuesta = 200, {}, b'{"order_id": "o1"}'
    assert cliente(servidor.url).open_order(AVISO) is False
    assert len(servidor.recibidas) == 1


def test_el_aviso_no_aporta_nada(servidor):
    servidor.respuesta = 409, {}, b'{"code": "order_already_open", "order_id": "o1"}'
    with pytest.raises(AlreadyRequested):
        cliente(servidor.url).open_order(AVISO)


def test_el_token_se_pide_en_cada_llamada(servidor):
    tokens = iter("ab")
    maintenance = HttpMaintenance(servidor.url, lambda: {"X-Token": next(tokens)})
    maintenance.open_order(AVISO)
    maintenance.open_order(AVISO)
    assert [{k.lower(): v for k, v in c.items()}["x-token"] for _, c, _ in servidor.recibidas] == ["a", "b"]


@pytest.mark.parametrize("estado, cuerpo", [
    (422, b'{"code": "invalid_request"}'), (404, b'{"code": "not_found"}'), (409, b'{"code": "concurrent_update"}'), (400, b"<html>"), (409, b"[]")])
def test_rechazo_de_un_aviso(servidor, estado, cuerpo):
    servidor.respuesta = estado, {}, cuerpo
    with pytest.raises(MaintenanceRejected):
        cliente(servidor.url).open_order(AVISO)


@pytest.mark.parametrize("estado", [401, 403, 429, 500, 502, 503])
def test_mantenimiento_no_disponible(servidor, estado):
    servidor.respuesta = estado, {}, b"<html>"
    with pytest.raises(MaintenanceUnavailable):
        cliente(servidor.url).open_order(AVISO)


@pytest.mark.parametrize("estado, cuerpo", [(200, b"<html>"), (200, b"{}"), (201, b""), (204, b"")])
def test_una_respuesta_sin_orden_no_da_el_aviso_por_atendido(servidor, estado, cuerpo):
    """P. ej., si la URL apunta a otro servidor que responde 200 a todo."""
    servidor.respuesta = estado, {}, cuerpo
    with pytest.raises(MaintenanceUnavailable):
        cliente(servidor.url).open_order(AVISO)


@pytest.mark.parametrize("estado", [301, 302, 303, 307, 308])
def test_no_sigue_redirecciones(servidor, estado):
    """Llevaría el token a otro sitio."""
    servidor.respuesta = estado, {"Location": servidor.url + "/otro"}, b""
    with pytest.raises(MaintenanceUnavailable):
        cliente(servidor.url).open_order(AVISO)
    assert len(servidor.recibidas) == 1


def test_sin_conexion():
    with socket.create_server(("127.0.0.1", 0)) as cerrado:
        puerto = cerrado.getsockname()[1]
    with pytest.raises(MaintenanceUnavailable):
        cliente(f"http://127.0.0.1:{puerto}").open_order(AVISO)


def test_si_no_contesta_no_espera_para_siempre():
    with socket.create_server(("127.0.0.1", 0)) as mudo:
        with pytest.raises(MaintenanceUnavailable):
            cliente(f"http://127.0.0.1:{mudo.getsockname()[1]}", timeout=0.2).open_order(AVISO)


@pytest.mark.parametrize("url", ["file:///etc", "maintenance:8000", "http://", "http://h/api", "http://h?x=1", "http://h/#x",
                                 "http://h:abc", "http://h:99999", "http://h:0", "http://u:secreto@h",
                                 "http://u:secreto/x@h", "http://u:secreto\u2100@h"])
def test_url_no_valida(url):
    with pytest.raises(ValueError) as error:
        cliente(url)
    assert "secreto" not in str(error.value) and error.value.__context__ is None
