from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from services.reservations.api import EXPIRACIONES_POR_LLAMADA, PLAZO_EXPIRACION, create_app
from services.reservations.domain.errors import AvailabilityUnavailable
from services.reservations.tests.conftest import BICI, CLAVE_JWT, CLAVE_L1, PATIN, TTL, ZONA
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.service_token import ServiceTokenVerifier


def reservar(client, auth, vehicle_id=BICI, **kw):
    return client.post("/reservations", json={"vehicle_id": vehicle_id}, headers=auth(**kw))


def test_crear_y_leer(client, auth, ctx):
    respuesta = reservar(client, auth)
    assert respuesta.status_code == 201
    cuerpo = respuesta.json()
    assert {k: cuerpo[k] for k in ("vehicle_id", "vehicle_type", "zone_id", "status")} == {
        "vehicle_id": BICI, "vehicle_type": "bike", "zone_id": ZONA, "status": "PENDING"}
    assert "user_ref" not in cuerpo

    leida = client.get(f"/reservations/{cuerpo['reservation_id']}", headers=auth())
    assert leida.status_code == 200 and leida.json() == cuerpo
    assert [r["reservation_id"] for r in client.get("/reservations", headers=auth()).json()] == [cuerpo["reservation_id"]]


def test_sin_token_o_con_uno_malo_401(client, auth):
    assert client.post("/reservations", json={"vehicle_id": BICI}).status_code == 401
    respuesta = reservar(client, auth, key="otra-clave-de-32-bytes-como-minimo!!")
    assert respuesta.status_code == 401 and respuesta.json()["code"] == "invalid_token"


def test_solo_usuarios_reservan(client, auth):
    respuesta = reservar(client, auth, role="maintenance")
    assert respuesta.status_code == 403 and respuesta.json()["code"] == "forbidden"


def test_vehiculo_inexistente_404_y_no_disponible_409(client, auth, ctx):
    assert reservar(client, auth, vehicle_id="33333333-3333-4333-8333-333333333333").json()["code"] == "vehicle_not_found"
    assert reservar(client, auth).status_code == 201
    respuesta = reservar(client, auth, user_ref="luis")
    assert respuesta.status_code == 409 and respuesta.json()["code"] == "vehicle_not_available"


def test_disponibilidad_caida_503_con_retry_after(client, auth, ctx):
    ctx.catalog.error = AvailabilityUnavailable("caída")
    respuesta = reservar(client, auth)
    assert respuesta.status_code == 503 and respuesta.json()["code"] == "availability_unavailable"
    assert respuesta.headers["Retry-After"] == "5"


def test_un_error_inesperado_da_500_generico_con_el_correlation_id(ctx, auth):
    ctx.catalog.error = RuntimeError("detalle interno")
    client = TestClient(create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock),
                                   ServiceTokenVerifier(CLAVE_L1, "x", ctx.clock)), raise_server_exceptions=False)
    respuesta = reservar(client, auth)
    assert respuesta.status_code == 500
    assert respuesta.json() == {"detail": "error interno", "code": "internal_error"}
    assert respuesta.headers["X-Correlation-ID"]


def test_el_contrato_exige_el_token_de_l1_en_expire_due(client):
    contrato = client.get("/openapi.json").json()
    assert contrato["paths"]["/reservations/expire-due"]["post"]["security"] == [{"APIKeyHeader": []}]
    assert contrato["components"]["securitySchemes"]["APIKeyHeader"] == {
        "type": "apiKey", "in": "header", "name": "X-Service-Token"}


def test_al_parar_la_app_se_cierra_lo_que_se_le_pasa(ctx):
    cerrados = []
    app = create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock),
                     ServiceTokenVerifier(CLAVE_L1, "x", ctx.clock), al_parar=[lambda: cerrados.append(1)])
    with TestClient(app):
        assert cerrados == []
    assert cerrados == [1]


@pytest.mark.parametrize("cuerpo", [{}, {"vehicle_id": "no-es-uuid"}, {"vehicle_id": BICI, "extra": 1}])
def test_peticion_invalida_422(client, auth, cuerpo):
    respuesta = client.post("/reservations", json=cuerpo, headers=auth())
    assert respuesta.status_code == 422 and respuesta.json()["code"] == "invalid_request"


def test_confirmar_y_cancelar(client, auth):
    rid = reservar(client, auth).json()["reservation_id"]
    confirmada = client.post(f"/reservations/{rid}/confirm", headers=auth())
    assert confirmada.status_code == 200 and confirmada.json()["status"] == "CONFIRMED"
    repetida = client.post(f"/reservations/{rid}/confirm", headers=auth())
    assert repetida.status_code == 409 and repetida.json()["code"] == "reservation_not_active"

    assert client.delete(f"/reservations/{rid}", headers=auth()).status_code == 204
    assert client.delete(f"/reservations/{rid}", headers=auth()).status_code == 204
    assert client.get(f"/reservations/{rid}", headers=auth()).json()["status"] == "CANCELLED"


def test_caducada_409(client, auth, ctx):
    rid = reservar(client, auth).json()["reservation_id"]
    ctx.clock.advance(TTL)
    respuesta = client.post(f"/reservations/{rid}/confirm", headers=auth())
    assert respuesta.status_code == 409 and respuesta.json()["code"] == "reservation_expired"


def test_la_reserva_de_otro_es_404(client, auth):
    rid = reservar(client, auth).json()["reservation_id"]
    for respuesta in (client.get(f"/reservations/{rid}", headers=auth(user_ref="luis")),
                      client.post(f"/reservations/{rid}/confirm", headers=auth(user_ref="luis")),
                      client.delete(f"/reservations/{rid}", headers=auth(user_ref="luis"))):
        assert respuesta.status_code == 404 and respuesta.json()["code"] == "reservation_not_found"
    assert client.get("/reservations/no-es-uuid", headers=auth()).status_code == 422


def test_expire_due_solo_con_el_token_de_l1(client, auth, l1, ctx):
    reservar(client, auth)
    reservar(client, auth, vehicle_id=PATIN)
    ctx.clock.advance(TTL)

    assert client.post("/reservations/expire-due").status_code == 401
    assert client.post("/reservations/expire-due", headers=auth()).status_code == 401
    otra = client.post("/reservations/expire-due", headers=l1(key="o" * 32))
    assert otra.status_code == 401 and otra.json()["code"] == "invalid_service_token"
    assert client.post("/reservations/expire-due", headers=l1(issuer="urbanmove-profiles")).status_code == 401

    respuesta = client.post("/reservations/expire-due", headers=l1())
    assert respuesta.status_code == 200 and respuesta.json() == {"expired": 2}
    assert client.post("/reservations/expire-due", headers=l1()).json() == {"expired": 0}


def test_expire_due_caduca_con_limite_y_plazo(client, l1, ctx, monkeypatch):
    llamadas = []
    monkeypatch.setattr(ctx.service, "expire_due", lambda *args: llamadas.append(args) or 0)
    client.post("/reservations/expire-due", headers=l1())
    assert llamadas == [(EXPIRACIONES_POR_LLAMADA, PLAZO_EXPIRACION)]  # que cabe en la espera de L1: test_ttl.py de L1


def test_health(ctx):
    class Worker:
        healthy = False

        def start(self): ...

        def stop(self): ...

    app = create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock),
                     ServiceTokenVerifier(CLAVE_L1, "x", ctx.clock), Worker())
    with TestClient(app) as client:
        assert client.get("/health").status_code == 503
        Worker.healthy = True
        assert client.get("/health").json() == {"status": "ok"}


def test_el_limite_de_la_lista(client, auth, ctx):
    reservar(client, auth)
    ctx.clock.advance(timedelta(seconds=1))
    reservar(client, auth, vehicle_id=PATIN)
    assert len(client.get("/reservations?limit=1", headers=auth()).json()) == 1
    assert client.get("/reservations?limit=0", headers=auth()).status_code == 422
    assert client.get("/reservations?limit=51", headers=auth()).status_code == 422
