"""La API completa, también en los dos backends."""
import json
import socket
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from services.maintenance.domain.model import VehicleState
from services.maintenance.main import build_app
from urbanmove_shared.adapters.factory import reset_memory_bus
from urbanmove_shared.config import ConfigError

# Ids de ejemplo de Disponibilidad (services/availability/dev.py)
VEHICULO = "30000000-0000-4000-8000-000000000001"
TRIANA = "10000000-0000-4000-8000-000000000001"
VEGUETA = "10000000-0000-4000-8000-000000000002"
CLAVES = {"JWT_SIGNING_KEY": "j" * 32, "DETECTOR_TOKEN_KEY": "d" * 32}
OTRA_TAREA = "40000000-0000-4000-8000-000000000001"
ORDEN = {"vehicle_id": VEHICULO, "vehicle_type": "scooter", "zone_id": TRIANA, "reason": "LOW_BATTERY"}


def test_flujo_de_crear_y_consultar(client, auth):
    creada = client.post("/maintenance/orders", json=ORDEN, headers=auth())
    assert creada.status_code == 201
    order = creada.json()
    assert order["status"] == "CREATED" and order["description"] is None and order["created_by"] == "leo"
    url = f"/maintenance/orders/{order['order_id']}"
    assert client.get(url, headers=auth()).json() == order
    assert client.get(f"/maintenance/orders?status=CREATED&vehicle_id={VEHICULO}", headers=auth()).json() == {
        "orders": [order], "next_cursor": None}

    assert order["task"] is None

    resp = client.post(f"{url}/withdraw", headers=auth())
    assert (resp.status_code, resp.json()["status"]) == (200, "WITHDRAWN")
    resp = client.post(f"{url}/start-task", json={"description": "batería al 5 %"}, headers=auth())
    assert resp.status_code == 200
    task = resp.json()["task"]
    assert (resp.json()["status"], task["kind"], task["status"], task["description"], task["completed_at"]) == (
        "IN_PROGRESS", "RECHARGE", "IN_PROGRESS", "batería al 5 %", None)
    assert client.get(url, headers=auth()).json() == resp.json()
    resp = client.post(f"{url}/complete", json={"task_id": task["task_id"], "result": "OK", "notes": "al 100 %"},
                       headers=auth())
    assert (resp.status_code, resp.json()["status"]) == (200, "COMPLETED")
    task = resp.json()["task"]
    assert (task["status"], task["result"], task["notes"], task["verified_by"]) == (
        "COMPLETED", "OK", "al 100 %", "leo")
    resp = client.post(f"{url}/return-to-service", headers=auth())
    assert (resp.status_code, resp.json()["status"]) == (200, "RETURNED")
    assert [resp.json()[quien] for quien in ("withdrawn_by", "completed_by", "returned_by")] == ["leo"] * 3
    assert client.get("/maintenance/orders?status=RETURNED", headers=auth()).json()["orders"] == [resp.json()]


def test_accion_fuera_de_su_estado(client, auth):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    for accion, cuerpo in [("start-task", None), ("switch-to-repair", None),
                           ("complete", {"task_id": OTRA_TAREA, "result": "OK"}), ("return-to-service", None)]:
        resp = client.post(f"{url}/{accion}", json=cuerpo, headers=auth())
        assert (resp.status_code, resp.json()["code"]) == (409, "invalid_order_status")
    assert resp.json()["detail"] == "la orden está en CREATED y esta acción necesita COMPLETED"


@pytest.mark.parametrize("accion", ["start-task", "switch-to-repair"])
@pytest.mark.parametrize("cuerpo", [{"kind": "REPAIR"}, {"description": ""}])
def test_tarea_invalida(client, auth, accion, cuerpo):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    client.post(f"{url}/withdraw", headers=auth())
    resp = client.post(f"{url}/{accion}", json=cuerpo, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")


@pytest.mark.parametrize("cuerpo", [None, {"result": "OK"}, {"task_id": "t", "result": "OK"}, {"task_id": OTRA_TAREA},
                                    {"task_id": OTRA_TAREA, "result": "REGULAR"},
                                    {"task_id": OTRA_TAREA, "result": "OK", "otro": 1},
                                    {"task_id": OTRA_TAREA, "result": "OK", "notes": ""}])
def test_verificacion_invalida(client, auth, cuerpo):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    client.post(f"{url}/withdraw", headers=auth())
    client.post(f"{url}/start-task", headers=auth())
    resp = client.post(f"{url}/complete", json=cuerpo, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")


def test_recarga_que_acaba_en_reparacion(client, auth):
    """La reparación va en otra orden, y las dos quedan enlazadas."""
    recarga_id = client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    url = f"/maintenance/orders/{recarga_id}"
    client.post(f"{url}/withdraw", headers=auth())
    tarea = client.post(f"{url}/start-task", headers=auth()).json()["task"]["task_id"]
    for accion, cuerpo, esperado in [
            ("switch-to-repair", None, (409, "repair_not_allowed")),
            ("complete", {"task_id": tarea, "result": "FAILED", "notes": "no carga"}, (200, "IN_PROGRESS")),
            ("switch-to-repair", {"description": "cambiar batería"}, (201, "IN_PROGRESS")),
            ("complete", {"task_id": tarea, "result": "OK"}, (409, "invalid_order_status")),
            ("switch-to-repair", None, (409, "invalid_order_status"))]:
        resp = client.post(f"{url}/{accion}", json=cuerpo, headers=auth())
        assert (resp.status_code, resp.json().get("code") or resp.json()["status"]) == esperado

    recarga = client.get(url, headers=auth()).json()
    assert (recarga["status"], recarga["reason"], recarga["task"]["status"], recarga["task"]["result"],
            recarga["previous_order_id"]) == ("REPLACED", "LOW_BATTERY", "CANCELLED", "FAILED", None)
    assert client.get("/maintenance/orders?status=REPLACED", headers=auth()).json()["orders"] == [recarga]

    url = f"/maintenance/orders/{recarga['next_order_id']}"
    reparacion = client.get(url, headers=auth()).json()
    assert (reparacion["previous_order_id"], reparacion["next_order_id"], reparacion["reason"],
            reparacion["task"]["kind"], reparacion["task"]["description"]) == (
        recarga_id, None, "BREAKDOWN", "REPAIR", "cambiar batería")
    for accion, cuerpo, esperado in [
            ("complete", {"task_id": tarea, "result": "OK"}, (409, "task_changed")),
            ("switch-to-repair", None, (409, "repair_not_allowed")),
            ("complete", {"task_id": reparacion["task"]["task_id"], "result": "OK"}, (200, "COMPLETED")),
            ("return-to-service", None, (200, "RETURNED"))]:
        resp = client.post(f"{url}/{accion}", json=cuerpo, headers=auth())
        assert (resp.status_code, resp.json().get("code") or resp.json()["status"]) == esperado
    assert client.post("/maintenance/orders", json=ORDEN, headers=auth()).status_code == 201


def test_pedir_otra_orden_con_una_abierta(client, auth):
    """Queda anotada en la abierta, y se abre al acabarla."""
    recarga_id = client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    url = f"/maintenance/orders/{recarga_id}"
    assert client.get(url, headers=auth()).json()["notices"] == []
    averia = ORDEN | {"reason": "BREAKDOWN", "description": "Incidencia 7", "detected_at": "2026-01-01T01:00:00+01:00"}
    resp = client.post("/maintenance/orders", json=averia, headers=auth())
    assert (resp.status_code, resp.json()["order_id"], resp.json()["reason"]) == (200, recarga_id, "LOW_BATTERY")
    repetida = client.post("/maintenance/orders", json=averia, headers=auth())
    assert (repetida.status_code, repetida.json()["code"], repetida.json()["order_id"]) == (
        409, "order_already_open", recarga_id)
    assert client.get("/maintenance/orders", headers=auth()).json()["orders"] == [resp.json()]
    [anotado] = resp.json()["notices"]
    assert datetime.fromisoformat(anotado.pop("detected_at")) == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert anotado == {"reason": "BREAKDOWN", "description": "Incidencia 7"}

    client.post(f"{url}/withdraw", headers=auth())
    tarea = client.post(f"{url}/start-task", headers=auth()).json()["task"]["task_id"]
    recarga = client.post(f"{url}/complete", json={"task_id": tarea, "result": "OK"}, headers=auth()).json()
    assert (recarga["status"], recarga["task"]["status"]) == ("REPLACED", "COMPLETED")
    siguiente = client.get(f"/maintenance/orders/{recarga['next_order_id']}", headers=auth()).json()
    assert (siguiente["status"], siguiente["task"]["kind"], siguiente["previous_order_id"], siguiente["description"],
            siguiente["notices"]) == ("IN_PROGRESS", "REPAIR", recarga_id, "Incidencia 7", [])
    # Ahora la abierta es la reparación.
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth())
    assert (resp.status_code, resp.json()["order_id"], [n["reason"] for n in resp.json()["notices"]]) == (
        200, siguiente["order_id"], ["LOW_BATTERY"])


@pytest.mark.parametrize("fecha, estado", [("0001-01-01T00:00:00+14:00", 409), ("9999-12-31T23:59:59-12:00", 200)])
def test_fecha_extrema(client, auth, fecha, estado):
    """Fuera de rango si se pasa a UTC: no debe dar un 500."""
    url = _orden_completada(client, auth)
    resp = client.post("/maintenance/orders", json=ORDEN | {"detected_at": fecha}, headers=auth())
    assert resp.status_code == estado
    assert len(client.get(url, headers=auth()).json()["notices"]) == (1 if estado == 200 else 0)


def _orden_completada(client, auth):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    client.post(f"{url}/withdraw", headers=auth())
    task_id = client.post(f"{url}/start-task", headers=auth()).json()["task"]["task_id"]
    client.post(f"{url}/complete", json={"task_id": task_id, "result": "OK"}, headers=auth())
    return url


@pytest.mark.parametrize("cuerpo, zona", [
    (None, TRIANA), ({}, TRIANA), ({"zone_id": None}, TRIANA), ({"zone_id": VEGUETA}, VEGUETA)])
def test_zona_al_devolver(client, auth, ctx, cuerpo, zona):
    """Sin `zone_id`, vuelve a la zona de la orden."""
    url = _orden_completada(client, auth)
    resp = client.post(f"{url}/return-to-service", json=cuerpo, headers=auth())
    assert (resp.status_code, resp.json()["status"], resp.json()["zone_id"]) == (200, "RETURNED", zona)
    assert client.get(url, headers=auth()).json() == resp.json()
    [evento] = [e for e in ctx.events() if e.event_type == "VehicleReturnedToService"]
    assert evento.data["zone_id"] == zona


@pytest.mark.parametrize("cuerpo", [{"zone_id": ""}, {"zone_id": "vegueta"}, {"zone_id": 1}, {"zona": VEGUETA}])
def test_zona_invalida_al_devolver(client, auth, cuerpo):
    url = _orden_completada(client, auth)
    resp = client.post(f"{url}/return-to-service", json=cuerpo, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")
    assert client.get(url, headers=auth()).json()["status"] == "COMPLETED"


def test_vehiculo_que_no_se_puede_retirar(client, auth, ctx):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    for estado, esperado in [(VehicleState.IN_USE, (409, "vehicle_not_withdrawable")),
                             (None, (404, "vehicle_not_found"))]:
        ctx.vehicles.states[VEHICULO] = estado
        resp = client.post(f"{url}/withdraw", headers=auth())
        assert (resp.status_code, resp.json()["code"]) == esperado


def test_choque_con_otra_peticion(client, auth, ctx, monkeypatch):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    leida = ctx.repository.find_order(url.rsplit("/", 1)[1])
    client.post(f"{url}/withdraw", headers=auth())
    monkeypatch.setattr(ctx.repository, "find_order", lambda _: leida)  # la leyó antes de que se retirara
    resp = client.post(f"{url}/withdraw", headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (409, "concurrent_update")


def test_orden_duplicada_indica_la_existente(client, auth):
    creada = client.post("/maintenance/orders", json=ORDEN | {"detected_at": "2026-01-01T00:00:00Z"}, headers=auth())
    assert creada.status_code == 201
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth())
    assert (resp.status_code, resp.json()["code"], resp.json()["order_id"]) == (
        409, "order_already_open", creada.json()["order_id"])


def test_el_mismo_vehiculo_escrito_de_otra_forma(client, auth):
    """Un UUID sin guiones o en mayúsculas es el mismo vehículo."""
    vehiculo = "3f0c2a1e-5b6d-4c7e-8f90-aabbccddeeff"
    creada = client.post("/maintenance/orders", json=ORDEN | {"vehicle_id": vehiculo}, headers=auth())
    for variante in (vehiculo.upper(), vehiculo.replace("-", "")):
        resp = client.post("/maintenance/orders", json=ORDEN | {"vehicle_id": variante}, headers=auth())
        assert (resp.status_code, resp.json()["code"]) == (409, "order_already_open")
        listado = client.get(f"/maintenance/orders?vehicle_id={variante}", headers=auth()).json()
        assert listado["orders"] == [creada.json()]


def test_el_cursor_funciona_en_la_url(client, auth, ctx):
    vehiculos = [str(uuid.uuid4()) for _ in range(3)]
    for vehiculo in vehiculos:
        ctx.clock.advance(timedelta(seconds=1))
        client.post("/maintenance/orders", json=ORDEN | {"vehicle_id": vehiculo}, headers=auth())
    primera = client.get("/maintenance/orders?limit=2", headers=auth()).json()
    segunda = client.get(f"/maintenance/orders?limit=2&cursor={primera['next_cursor']}", headers=auth()).json()
    assert [o["vehicle_id"] for o in primera["orders"] + segunda["orders"]] == vehiculos[::-1]
    assert segunda["next_cursor"] is None


@pytest.mark.parametrize("cambios", [
    {"vehicle_type": "coche"}, {"reason": "porque sí"}, {"reason": "ABNORMAL_USE"}, {"vehicle_id": ""}, {"vehicle_id": "v1"},
    {"vehicle_id": "v#1"}, {"vehicle_id": ".."}, {"zone_id": "triana"}, {"zone_id": None},
    {"description": "x" * 501}, {"status": "RETURNED"}, {"detected_at": "ayer"},
    {"detected_at": "2026-01-01T00:00:00"}])
def test_orden_invalida(client, auth, cambios):
    resp = client.post("/maintenance/orders", json=ORDEN | cambios, headers=auth())
    assert (resp.status_code, resp.json()["code"]) == (422, "invalid_request")


def test_consultas_invalidas(client, auth):
    for query in ("status=OTRO", "limit=0", "limit=101", "cursor=", "cursor=zzz", "cursor=2026-01-01"):
        assert client.get(f"/maintenance/orders?{query}", headers=auth()).status_code == 422


def test_texto_que_no_se_puede_codificar(client, auth):
    resp = client.post("/maintenance/orders", headers=auth() | {"Content-Type": "application/json"},
                       content=json.dumps(ORDEN | {"description": "\ud800"}))
    assert resp.status_code == 422
    assert [error["loc"] for error in resp.json()["detail"]] == [["body", "description"]]


def test_orden_inexistente(client, auth):
    for resp in (client.get("/maintenance/orders/nada", headers=auth()),
                 client.post("/maintenance/orders/nada/complete", json={"task_id": OTRA_TAREA, "result": "OK"},
                             headers=auth()),
                 *[client.post(f"/maintenance/orders/nada/{accion}", headers=auth())
                   for accion in ("withdraw", "start-task", "switch-to-repair", "return-to-service")]):
        assert (resp.status_code, resp.json()["code"]) == (404, "order_not_found")


def test_l2_pide_ordenes_con_su_token_de_servicio(client, auth, auth_l2, ctx):
    resp = client.post("/maintenance/orders", json=ORDEN, headers=auth_l2())
    assert (resp.status_code, resp.json()["created_by"]) == (201, "maintenance-detector")
    assert ctx.events()[0].data["user_ref"] == "maintenance-detector"
    averia = ORDEN | {"reason": "BREAKDOWN"}
    for esperado in (200, 409):
        assert client.post("/maintenance/orders", json=averia, headers=auth_l2()).status_code == esperado


def test_l2_solo_puede_pedir_ordenes(client, auth, auth_l2):
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=auth()).json()["order_id"]
    for resp in (client.get("/maintenance/orders", headers=auth_l2()), client.get(url, headers=auth_l2()),
                 client.post(f"{url}/complete", json={"task_id": OTRA_TAREA, "result": "OK"}, headers=auth_l2()),
                 *[client.post(f"{url}/{accion}", headers=auth_l2())
                   for accion in ("withdraw", "start-task", "switch-to-repair", "return-to-service")]):
        assert (resp.status_code, resp.json()["code"]) == (401, "invalid_token")
    assert client.get(url, headers=auth()).json()["status"] == "CREATED"


def test_token_de_servicio_no_valido(client, auth, auth_l2, ctx):
    caducado = auth_l2()
    ctx.clock.advance(timedelta(seconds=61))
    usuario = auth(role="admin")
    malos = [caducado, auth_l2(key="x" * 32), auth_l2(key="j" * 32), auth_l2(issuer="urbanmove-reservation-expiration"),
             {"X-Service-Token": "nada"}, {"X-Service-Token": usuario["Authorization"].removeprefix("Bearer ")},
             usuario | {"X-Service-Token": "nada"}]  # no se ignora aunque el de usuario valga
    for cabeceras in malos:
        resp = client.post("/maintenance/orders", json=ORDEN, headers=cabeceras)
        assert (resp.status_code, resp.json()["code"]) == (401, "invalid_service_token")
    como_usuario = {"Authorization": f"Bearer {auth_l2()['X-Service-Token']}"}
    resp = client.post("/maintenance/orders", json=ORDEN, headers=como_usuario)
    assert (resp.status_code, resp.json()["code"]) == (401, "invalid_token")
    assert ctx.events() == []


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
    app = build_app(CLAVES | {"BACKEND": backend, "AVAILABILITY_URL": "http://availability"})
    assert TestClient(app).get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("nombre", CLAVES)
@pytest.mark.parametrize("backend, valor", [
    ("memory", ""), ("memory", "corta"), ("aws", ""), ("aws", "clave-solo-para-desarrollo-local-no-usar-en-aws"),
    ("aws", "detector-solo-para-desarrollo-local-no-usar-en-aws")])
def test_no_arranca_sin_claves_seguras(nombre, backend, valor):
    with pytest.raises(ConfigError, match=nombre):
        build_app(CLAVES | {"BACKEND": backend, "AVAILABILITY_URL": "http://availability", nombre: valor})


def test_la_clave_de_l2_no_puede_ser_la_de_los_usuarios():
    """Quien la tuviera podría fabricar tokens de administrador."""
    with pytest.raises(ConfigError, match="distinta"):
        build_app({"BACKEND": "memory", "JWT_SIGNING_KEY": "j" * 32, "DETECTOR_TOKEN_KEY": "j" * 32})


def test_disponibilidad_solo_se_puede_omitir_en_memoria(dynamodb, auth):
    with pytest.raises(ConfigError, match="AVAILABILITY_URL"):
        build_app(CLAVES | {"BACKEND": "aws"})
    reset_memory_bus()
    assert TestClient(build_app(CLAVES | {"BACKEND": "memory"})).get("/health").status_code == 200


def test_disponibilidad_caida(auth, ctx):
    """Con el cliente HTTP real: no se retira nada y se puede repetir más tarde."""
    reset_memory_bus()
    with socket.create_server(("127.0.0.1", 0)) as servidor:
        puerto = servidor.getsockname()[1]  # al salir queda cerrado: nadie contesta
    client = TestClient(build_app(CLAVES | {"BACKEND": "memory", "AVAILABILITY_URL": f"http://127.0.0.1:{puerto}"}))
    cabecera = auth(exp=datetime.now(timezone.utc) + timedelta(minutes=5))
    url = "/maintenance/orders/" + client.post("/maintenance/orders", json=ORDEN, headers=cabecera).json()["order_id"]
    resp = client.post(f"{url}/withdraw", headers=cabecera)
    assert (resp.status_code, resp.json()["code"]) == (503, "availability_unavailable")
    assert client.get(url, headers=cabecera).json()["status"] == "CREATED"
