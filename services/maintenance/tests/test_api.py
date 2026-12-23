"""La API completa, también en los dos backends."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from services.maintenance.main import build_app
from urbanmove_shared.adapters.factory import reset_memory_bus

ORDEN = {"vehicle_id": "v1", "vehicle_type": "scooter", "zone_id": "triana", "reason": "LOW_BATTERY"}


def test_flujo_de_crear_y_consultar(client, auth):
    creada = client.post("/maintenance/orders", json=ORDEN, headers=auth())
    assert creada.status_code == 201
    order = creada.json()
    assert order["status"] == "CREATED" and order["description"] is None and order["created_by"] == "leo"
    url = f"/maintenance/orders/{order['order_id']}"
    assert client.get(url, headers=auth()).json() == order
    assert client.get("/maintenance/orders?status=CREATED&vehicle_id=v1", headers=auth()).json() == {
        "orders": [order], "next_cursor": None}

    assert order["task"] is None

    resp = client.post(f"{url}/withdraw", headers=auth())
    assert (resp.status_code, resp.json()["status"]) == (200, "WITHDRAWN")
    resp = client.post(f"{url}/start-task", json={"kind": "RECHARGE", "description": "batería al 5 %"},
                       headers=auth())
    assert resp.status_code == 200
    task = resp.json()["task"]
    assert (resp.json()["status"], task["kind"], task["status"], task["description"], task["completed_at"]) == (
        "IN_PROGRESS", "RECHARGE", "IN_PROGRESS", "batería al 5 %", None)
    assert client.get(url, headers=auth()).json() == resp.json()
    for accion, estado in [("complete", "COMPLETED"), ("return-to-service", "RETURNED")]:
        resp = client.post(f"{url}/{accion}", headers=auth())
        assert (resp.status_code, resp.json()["status"]) == (200, estado)
    assert resp.json()["task"]["status"] == "COMPLETED"
    assert client.get("/maintenance/orders?status=RETURNED", headers=auth()).json()["orders"] == [resp.json()]


def test_accion_fuera_de_su_estado(client, auth):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    for accion in ("complete", "return-to-service"):
        resp = client.post(f"{url}/{accion}", headers=auth())
        assert (resp.status_code, resp.json()["code"]) == (409, "invalid_order_status")
    resp = client.post(f"{url}/start-task", json={"kind": "REPAIR"}, headers=auth())
    assert resp.json()["detail"] == "la orden está en CREATED y esta acción necesita WITHDRAWN"


@pytest.mark.parametrize("cuerpo", [{}, {"kind": "LAVAR"}, {"kind": "REPAIR", "otro": 1},
                                    {"kind": "REPAIR", "description": ""}])
def test_tarea_invalida(client, auth, cuerpo):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    client.post(f"{url}/withdraw", headers=auth())
    resp = client.post(f"{url}/start-task", json=cuerpo, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")


def test_orden_duplicada_devuelve_la_existente(client, auth):
    order_id = client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth())
    assert resp.status_code == 409
    assert (resp.json()["code"], resp.json()["order_id"]) == ("order_already_open", order_id)


def test_el_cursor_funciona_en_la_url(client, auth, ctx):
    for i in range(3):
        ctx.clock.advance(timedelta(seconds=1))
        client.post("/maintenance/orders", json=ORDEN | {"vehicle_id": f"v{i}"}, headers=auth())
    primera = client.get("/maintenance/orders?limit=2", headers=auth()).json()
    segunda = client.get(f"/maintenance/orders?limit=2&cursor={primera['next_cursor']}", headers=auth()).json()
    assert [o["vehicle_id"] for o in primera["orders"] + segunda["orders"]] == ["v2", "v1", "v0"]
    assert segunda["next_cursor"] is None


@pytest.mark.parametrize("cambios", [
    {"vehicle_type": "coche"}, {"reason": "porque sí"}, {"vehicle_id": ""}, {"vehicle_id": "v#1"}, {"zone_id": None},
    {"description": "x" * 501}, {"status": "RETURNED"}])
def test_orden_invalida(client, auth, cambios):
    resp = client.post("/maintenance/orders", json=ORDEN | cambios, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")


def test_consultas_invalidas(client, auth):
    for query in ("status=OTRO", "limit=0", "limit=101", "cursor="):
        assert client.get(f"/maintenance/orders?{query}", headers=auth()).status_code == 422


def test_texto_que_no_se_puede_codificar(client, auth):
    resp = client.post("/maintenance/orders", headers=auth() | {"Content-Type": "application/json"},
                       content=b'{"vehicle_id":"v1","vehicle_type":"bike","zone_id":"z","reason":"BREAKDOWN",'
                               b'"description":"\\ud800"}')
    assert resp.status_code == 422


def test_orden_inexistente(client, auth):
    for resp in (client.get("/maintenance/orders/nada", headers=auth()),
                 client.post("/maintenance/orders/nada/start-task", json={"kind": "REPAIR"}, headers=auth()),
                 *[client.post(f"/maintenance/orders/nada/{accion}", headers=auth())
                   for accion in ("withdraw", "complete", "return-to-service")]):
        assert (resp.status_code, resp.json()["code"]) == (404, "order_not_found")


def test_autenticacion_y_rol(client, auth, ctx):
    malos = [{}, auth(key="x" * 32), auth(type="refresh"), auth(iss="otro"), auth(exp=ctx.clock.now())]
    for cabeceras in malos:
        resp = client.get("/maintenance/orders", headers=cabeceras)
        assert (resp.status_code, resp.json()["code"]) == (401, "invalid_token")
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth(role="user"))
    assert (resp.status_code, resp.json()["code"]) == (403, "forbidden")
    assert ctx.events() == []


def test_el_evento_hereda_el_id_de_correlacion(client, auth, ctx):
    correlation_id = str(uuid.uuid4())
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth() | {"X-Correlation-ID": correlation_id})
    assert resp.headers["X-Correlation-ID"] == correlation_id
    assert ctx.events()[0].correlation_id == correlation_id


@pytest.mark.parametrize("backend", ["memory", "aws"])
def test_arranque(backend, dynamodb):
    reset_memory_bus()
    app = build_app({"BACKEND": backend, "JWT_SIGNING_KEY": "j" * 32})
    assert TestClient(app).get("/health").json() == {"status": "ok"}
