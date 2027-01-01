import json

import httpx
import pytest

from services.reservations.adapters.http_availability import MAX_BYTES, PLAZO_TOTAL_SEGUNDOS, HttpVehicleCatalog
from services.reservations.domain.errors import AvailabilityUnavailable, VehicleNotFound
from services.reservations.domain.model import VehicleInfo
from services.reservations.tests.conftest import BICI, ZONA
from urbanmove_shared.logging import set_correlation_id


def catalogo(responder, reloj=lambda: 0.0):
    peticiones = []

    def manejar(peticion):
        peticiones.append(peticion)
        return responder(peticion)

    client = httpx.Client(base_url="http://availability", transport=httpx.MockTransport(manejar))
    return HttpVehicleCatalog(client, reloj), peticiones


def vehiculo(**cambios):
    return {"id": BICI, "vehicle_type": "bike", "state": "AVAILABLE", "zone_id": ZONA} | cambios


def test_lee_el_vehiculo_y_pasa_el_correlation_id():
    cat, peticiones = catalogo(lambda _: httpx.Response(200, json=vehiculo()))
    set_correlation_id("11111111-1111-4111-8111-111111111111")
    try:
        assert cat.get(BICI) == VehicleInfo(BICI, "bike", "AVAILABLE", ZONA)
    finally:
        set_correlation_id(None)
    assert peticiones[0].url.path == f"/availability/vehicles/{BICI}"
    assert peticiones[0].headers["X-Correlation-ID"] == "11111111-1111-4111-8111-111111111111"


def test_un_vehiculo_sin_zona():
    cat, _ = catalogo(lambda _: httpx.Response(200, json=vehiculo(state="IN_USE", zone_id=None)))
    assert cat.get(BICI).zone_id is None


def test_404_es_que_no_existe():
    cat, _ = catalogo(lambda _: httpx.Response(404, json={"detail": "no existe"}))
    with pytest.raises(VehicleNotFound):
        cat.get(BICI)


@pytest.mark.parametrize("respuesta", [
    httpx.Response(500, text="error"),
    httpx.Response(502, text="<html>balanceador</html>"),
    httpx.Response(200, text="no es json"),
    httpx.Response(200, json=vehiculo(zone_id="no-es-un-uuid")),
    httpx.Response(200, json=vehiculo(id="22222222-2222-4222-8222-222222222222")),  # otro vehículo
    httpx.Response(200, json=vehiculo(state="")),
    httpx.Response(200, json=vehiculo(vehicle_type=3)),
    httpx.Response(200, json=vehiculo(vehicle_type="tren")),
    httpx.Response(200, json=vehiculo(vehicle_type=["bike"])),
    httpx.Response(200, json=vehiculo(state="available")),
    httpx.Response(200, json=vehiculo(state="A" * 33)),
    httpx.Response(200, json={"id": BICI}),
    httpx.Response(200, json=[]),
])
def test_una_respuesta_inesperada_es_que_no_esta_disponible(respuesta):
    cat, _ = catalogo(lambda _: respuesta)
    with pytest.raises(AvailabilityUnavailable):
        cat.get(BICI)


def test_si_no_responde_se_puede_repetir_mas_tarde():
    def caido(peticion):
        raise httpx.ConnectTimeout("sin respuesta", request=peticion)

    cat, _ = catalogo(caido)
    with pytest.raises(AvailabilityUnavailable):
        cat.get(BICI)


def test_otro_estado_con_la_forma_correcta_se_acepta():
    """Disponibilidad puede añadir estados: Reservas solo reserva los AVAILABLE, el resto los rechaza."""
    cat, _ = catalogo(lambda _: httpx.Response(200, json=vehiculo(state="NEW_STATE")))
    assert cat.get(BICI).state == "NEW_STATE"


def test_una_respuesta_demasiado_grande_se_corta():
    relleno = "x" * MAX_BYTES
    cat, _ = catalogo(lambda _: httpx.Response(200, json=vehiculo(extra=relleno)))
    with pytest.raises(AvailabilityUnavailable):
        cat.get(BICI)


def test_una_respuesta_a_trozos_dentro_del_plazo_se_lee_entera():
    cuerpo = json.dumps(vehiculo()).encode()
    cat, _ = catalogo(lambda _: httpx.Response(200, content=iter([cuerpo[:10], cuerpo[10:]])))
    assert cat.get(BICI) == VehicleInfo(BICI, "bike", "AVAILABLE", ZONA)


def test_una_respuesta_que_llega_a_goteo_se_corta_al_pasar_el_plazo_total():
    instantes = iter([0.0, 0.5, PLAZO_TOTAL_SEGUNDOS + 0.1])  # al empezar y tras cada trozo

    def a_goteo():  # un vehículo válido: solo falla por el plazo
        cuerpo = json.dumps(vehiculo()).encode()
        yield cuerpo[:10]
        yield cuerpo[10:]

    cat, _ = catalogo(lambda _: httpx.Response(200, content=a_goteo()), reloj=lambda: next(instantes))
    with pytest.raises(AvailabilityUnavailable):
        cat.get(BICI)
