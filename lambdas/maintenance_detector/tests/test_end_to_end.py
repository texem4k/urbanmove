"""La Lambda entera contra la API real de Mantenimiento, en memoria: comprueba que se entienden."""
import threading
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest
import uvicorn
from fastapi.testclient import TestClient

from services.maintenance.main import build_app
from urbanmove_shared.adapters import factory
from urbanmove_shared.config import Settings
from urbanmove_shared.envelope import new_event

CLAVE, CLAVE_L2 = "j" * 32, "d" * 32
VEHICULO = {"vehicle_id": "30000000-0000-4000-8000-000000000001", "vehicle_type": "scooter",
            "zone_id": "10000000-0000-4000-8000-000000000001"}
AVERIA = {"incident_id": "50000000-0000-4000-8000-000000000001", "incident_type": "BLOCKED"}


def cabeceras():
    """Las de una persona de mantenimiento, para consultar y avanzar las órdenes."""
    claims = {"sub": "leo", "role": "maintenance", "type": "access", "iss": "urbanmove-identity",
              "auth_time": int(time.time()), "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    return {"Authorization": f"Bearer {jwt.encode(claims, CLAVE, algorithm='HS256')}"}


@pytest.fixture
def sistema(handler, monkeypatch):
    factory.reset_memory_bus()
    app = build_app({"BACKEND": "memory", "JWT_SIGNING_KEY": CLAVE, "DETECTOR_TOKEN_KEY": CLAVE_L2})
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None))
    hilo = threading.Thread(target=server.run)
    hilo.start()
    limite = time.monotonic() + 10
    while not server.started and time.monotonic() < limite:
        time.sleep(0.01)
    assert server.started
    puerto = server.servers[0].sockets[0].getsockname()[1]
    for nombre, valor in {"BACKEND": "memory", "MAINTENANCE_URL": f"http://127.0.0.1:{puerto}",
                          "DETECTOR_TOKEN_KEY": CLAVE_L2}.items():
        monkeypatch.setenv(nombre, valor)

    def enviar(*eventos):
        """Publica en el bus y entrega a L2 solo sus avisos, como el tópico, la cola y su filtro."""
        bus = factory.build_publisher(Settings.from_env({}))
        for evento in eventos:
            bus.publish("domain", evento)
        entregas = [d for d in bus.poll(100) if d.envelope.source != "maintenance"]
        records = [{"messageId": d.receipt, "body": d.envelope.to_json()} for d in entregas]
        return handler.lambda_handler({"Records": records}, None)

    yield enviar, TestClient(app, headers=cabeceras())
    server.should_exit = True
    hilo.join()
    factory.reset_memory_bus()


def ordenes(api):
    return api.get("/maintenance/orders").json()["orders"]


@pytest.mark.parametrize("tipo, extra, motivo, descripcion", [
    ("VehicleBatteryLow", {}, "LOW_BATTERY", None), ("VehicleUsageThresholdReached", {}, "REVIEW_DUE", None),
    ("IncidentReported", AVERIA, "BREAKDOWN", f"Incidencia {AVERIA['incident_id']} (BLOCKED)")])
def test_cada_aviso_crea_su_orden(sistema, tipo, extra, motivo, descripcion):
    enviar, api = sistema
    evento = new_event(tipo, "otro", VEHICULO | extra)
    assert enviar(evento, evento) == {"batchItemFailures": []}  # repetido
    [order] = ordenes(api)
    assert (order["vehicle_id"], order["reason"], order["status"], order["description"], order["created_by"]) == (
        VEHICULO["vehicle_id"], motivo, "CREATED", descripcion, "maintenance-detector")
    [creada] = [e for _, e in factory.build_publisher(Settings.from_env({})).published if e.source == "maintenance"]
    assert creada.correlation_id == evento.correlation_id


def test_con_otra_clave_no_se_pierde_ningun_aviso(sistema, handler, monkeypatch):
    """Mantenimiento responde 401: es un fallo de configuración, así que los avisos vuelven a la cola."""
    enviar, api = sistema
    monkeypatch.setenv("DETECTOR_TOKEN_KEY", "x" * 32)
    avisos = [new_event("VehicleBatteryLow", "telemetry", VEHICULO), new_event("IncidentReported", "x", VEHICULO | AVERIA)]
    fallos = enviar(*avisos)["batchItemFailures"]
    assert {f["itemIdentifier"] for f in fallos} == {a.event_id for a in avisos}
    assert ordenes(api) == []

    monkeypatch.setenv("DETECTOR_TOKEN_KEY", CLAVE_L2)
    monkeypatch.setattr(handler, "_DEPENDENCIAS", None)  # cambiar una variable reinicia la Lambda
    assert enviar(*avisos) == {"batchItemFailures": []}
    [order] = ordenes(api)
    assert (order["reason"], [n["reason"] for n in order["notices"]]) == ("BREAKDOWN", ["LOW_BATTERY"])


def test_dos_avisos_con_el_mismo_motivo(sistema):
    """Son eventos distintos: Mantenimiento rechaza el segundo y L2 no lo reintenta."""
    enviar, api = sistema
    for _ in range(2):
        assert enviar(new_event("VehicleBatteryLow", "telemetry", VEHICULO)) == {"batchItemFailures": []}
    [order] = ordenes(api)
    assert order["notices"] == []
    metricas = factory.build_metrics_sink(Settings.from_env({})).metrics
    assert [(m.name, m.value) for m in metricas] == [("MaintenanceOrderOpened", 1)]


def test_averia_con_una_recarga_en_curso(sistema):
    """Al acabar la recarga empieza la reparación, sin que el vehículo vuelva al servicio."""
    enviar, api = sistema
    enviar(new_event("VehicleBatteryLow", "telemetry", VEHICULO))
    url = f"/maintenance/orders/{ordenes(api)[0]['order_id']}"
    api.post(f"{url}/withdraw")
    tarea = api.post(f"{url}/start-task").json()["task"]["task_id"]
    assert enviar(new_event("IncidentReported", "incidents", VEHICULO | AVERIA)) == {"batchItemFailures": []}
    assert [n["reason"] for n in api.get(url).json()["notices"]] == ["BREAKDOWN"]
    recarga = api.post(f"{url}/complete", json={"task_id": tarea, "result": "OK"}).json()
    reparacion = api.get(f"/maintenance/orders/{recarga['next_order_id']}").json()
    assert (recarga["status"], reparacion["status"], reparacion["task"]["kind"]) == (
        "REPLACED", "IN_PROGRESS", "REPAIR")


def test_un_aviso_que_mantenimiento_no_admite_se_reintenta(sistema):
    """P. ej., una zona que no es un UUID: tras varios intentos acaba en la DLQ."""
    enviar, api = sistema
    malo = new_event("VehicleBatteryLow", "telemetry", VEHICULO | {"zone_id": "triana"})
    assert enviar(malo) == {"batchItemFailures": [{"itemIdentifier": malo.event_id}]}
    assert ordenes(api) == []
