"""Cliente HTTP de Disponibilidad, sin red."""
from datetime import datetime, timezone

import httpx
import pytest

from services.maintenance.adapters.http_availability import HttpVehicleStatus
from services.maintenance.domain.errors import AvailabilityUnavailable
from services.maintenance.domain.model import VehicleStatus
from urbanmove_shared.logging import set_correlation_id
from urbanmove_shared.ports import Actor

LEO = Actor("leo", "maintenance", datetime(2026, 1, 1, tzinfo=timezone.utc), access_token="el-token")


def _lector(handler):
    return HttpVehicleStatus(httpx.Client(base_url="http://availability", transport=httpx.MockTransport(handler)))


def test_peticion_que_recibe_disponibilidad():
    recibidas = []
    correlation_id = set_correlation_id()
    lector = _lector(lambda p: recibidas.append(p) or httpx.Response(200, json={"status": "IN_USE", "zone_id": "z"}))
    assert lector.status_of(LEO, "v1") is VehicleStatus.IN_USE
    [peticion] = recibidas
    assert (peticion.method, str(peticion.url)) == ("GET", "http://availability/availability/vehicles/v1")
    assert peticion.headers["Authorization"] == "Bearer el-token"
    assert peticion.headers["X-Correlation-ID"] == correlation_id


def test_vehiculo_que_no_existe():
    assert _lector(lambda _: httpx.Response(404, json={})).status_of(LEO, "v1") is None


@pytest.mark.parametrize("respuesta", [
    httpx.Response(200, json={"status": "OTRO"}), httpx.Response(200, json={}), httpx.Response(200, json=["raro"]),
    httpx.Response(200, text="<html>"), httpx.Response(401, json={"code": "invalid_token"}), httpx.Response(500),
    httpx.Response(301, headers={"Location": "https://availability"})])
def test_ante_la_duda_no_se_retira(respuesta):
    with pytest.raises(AvailabilityUnavailable):
        _lector(lambda _: respuesta).status_of(LEO, "v1")


@pytest.mark.parametrize("fallo", [httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout])
def test_disponibilidad_caida(fallo):
    def handler(request):
        raise fallo("sin respuesta", request=request)

    with pytest.raises(AvailabilityUnavailable):
        _lector(handler).status_of(LEO, "v1")


def test_el_token_no_sale_al_mostrar_el_actor():
    assert "el-token" not in repr(LEO)
