"""La lógica de L2, con un Mantenimiento de mentira."""
import json
import logging
import uuid
from datetime import timedelta

import pytest

from detector import AlreadyRequested, Aviso, MaintenanceUnavailable, detect
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.metrics import InMemoryMetricsSink
from urbanmove_shared.adapters.memory.processed_events import InMemoryProcessedEvents
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import get_correlation_id

VEHICULO = {"vehicle_id": "v1", "vehicle_type": "scooter", "zone_id": "z1"}


class FakeMaintenance:
    """Una orden abierta por vehículo, como el de verdad."""

    def __init__(self):
        self.orders, self.notices, self.correlation_ids, self.fallos, self.llamadas = {}, [], [], {}, 0

    def open_order(self, aviso):
        self.llamadas += 1
        self.correlation_ids.append(get_correlation_id())
        if error := self.fallos.get(aviso.vehicle_id):
            raise error
        if order := self.orders.get(aviso.vehicle_id):
            if aviso.reason in {order.reason, *(n.reason for n in self.notices if n.vehicle_id == aviso.vehicle_id)}:
                raise AlreadyRequested()
            self.notices.append(aviso)
            return False
        self.orders[aviso.vehicle_id] = aviso
        return True


class Entorno:
    def __init__(self):
        self.clock = FixedClock()
        self.processed = InMemoryProcessedEvents(self.clock, lease_segundos=60)
        self.maintenance, self.metrics = FakeMaintenance(), InMemoryMetricsSink()

    def detect(self, *eventos):
        """Devuelve los índices de los que hay que reintentar."""
        records = [{"messageId": str(i), "body": e if isinstance(e, str) else e.to_json()}
                   for i, e in enumerate(eventos)]
        respuesta = detect(records, self.processed, self.maintenance, self.metrics)
        assert list(respuesta) == ["batchItemFailures"]
        return [int(fallo["itemIdentifier"]) for fallo in respuesta["batchItemFailures"]]

    def metricas(self):
        return {m.name: m.value for m in self.metrics.metrics}


@pytest.fixture
def l2():
    return Entorno()


def bateria(**cambios):
    return new_event("VehicleBatteryLow", "telemetry", VEHICULO | cambios)


def revision(**cambios):
    return new_event("VehicleUsageThresholdReached", "telemetry", VEHICULO | cambios)


def incidencia(tipo="BREAKDOWN", **cambios):
    return new_event("IncidentReported", "incidents", VEHICULO | {"incident_id": "i7", "incident_type": tipo} | cambios)


@pytest.mark.parametrize("evento, motivo, descripcion", [
    (bateria(), "LOW_BATTERY", None), (revision(), "REVIEW_DUE", None),
    (incidencia("BREAKDOWN"), "BREAKDOWN", "Incidencia i7 (BREAKDOWN)"),
    (incidencia("VANDALISM"), "BREAKDOWN", "Incidencia i7 (VANDALISM)"),
    (incidencia("BLOCKED"), "BREAKDOWN", "Incidencia i7 (BLOCKED)")])
def test_cada_aviso_abre_su_orden(l2, evento, motivo, descripcion):
    assert l2.detect(evento) == []
    assert l2.maintenance.orders == {"v1": Aviso("v1", "scooter", "z1", motivo, evento.timestamp, descripcion)}
    assert l2.metricas() == {"MaintenanceOrderOpened": 1}


def test_un_vehiculo_desaparecido_no_abre_orden(l2):
    assert l2.detect(incidencia("MISSING")) == []
    assert l2.maintenance.llamadas == 0
    assert l2.metricas() == {"MissingVehicleReported": 1}


def test_los_demas_eventos_se_confirman_sin_hacer_nada(l2):
    assert l2.detect(new_event("RideFinished", "rides", {})) == []
    assert l2.maintenance.llamadas == 0 and l2.metricas() == {}


def test_lote_vacio(l2):
    assert l2.detect() == [] and l2.metricas() == {}


def test_entiende_el_sobre_de_sns(l2):
    assert l2.detect(json.dumps({"TopicArn": "arn:x", "Message": bateria().to_json()})) == []
    assert "v1" in l2.maintenance.orders


def test_con_una_orden_abierta_se_anota_el_aviso(l2):
    l2.detect(bateria())
    averia = incidencia()
    assert l2.detect(averia) == []
    assert l2.maintenance.notices == [
        Aviso("v1", "scooter", "z1", "BREAKDOWN", averia.timestamp, "Incidencia i7 (BREAKDOWN)")]
    assert l2.maintenance.orders["v1"].reason == "LOW_BATTERY"
    assert l2.metricas() == {"MaintenanceOrderOpened": 1, "MaintenanceNoticeRecorded": 1}


def test_un_aviso_que_no_aporta_nada_se_da_por_atendido(l2):
    """Otro evento con el mismo motivo: ni es un fallo ni vuelve a la cola."""
    assert l2.detect(bateria(), bateria()) == []
    assert l2.detect(incidencia(), incidencia("BLOCKED")) == []
    assert len(l2.maintenance.orders) == len(l2.maintenance.notices) == 1
    assert l2.metricas() == {"MaintenanceOrderOpened": 1, "MaintenanceNoticeRecorded": 1}
    repetido = bateria()
    l2.detect(repetido)
    assert l2.processed.is_done(repetido.event_id)


def test_un_lote_se_atiende_por_urgencia(l2):
    """El mismo vehículo tiene tres problemas: la orden es la de la avería, y el resto se anota."""
    assert l2.detect(revision(), bateria(), incidencia()) == []
    assert l2.maintenance.orders["v1"].reason == "BREAKDOWN"
    assert [aviso.reason for aviso in l2.maintenance.notices] == ["LOW_BATTERY", "REVIEW_DUE"]


def test_un_evento_repetido_no_se_atiende_dos_veces(l2):
    """Ni aunque la primera orden ya esté cerrada, que es cuando Mantenimiento no lo detectaría."""
    evento = bateria()
    assert l2.detect(evento, evento) == []
    l2.maintenance.orders.clear()
    assert l2.detect(evento) == []
    assert l2.maintenance.llamadas == 1 and l2.maintenance.notices == []
    assert l2.metricas() == {"MaintenanceOrderOpened": 1}


@pytest.mark.parametrize("malo", [
    "no es json", "{}", bateria(vehicle_id=None), bateria(vehicle_type=3), bateria(zone_id=""),
    incidencia("OTRA"), incidencia(None), incidencia(["MISSING"]), incidencia(incident_id=None)])
def test_un_aviso_no_valido_acaba_en_la_dlq_sin_afectar_al_resto(l2, malo):
    assert l2.detect(malo, bateria(vehicle_id="v2")) == [0]
    assert list(l2.maintenance.orders) == ["v2"]
    assert l2.metricas() == {"MaintenanceOrderOpened": 1, "MaintenanceDetectionFailed": 1}


def test_un_aviso_rechazado_no_detiene_el_lote_y_se_puede_reintentar(l2):
    l2.maintenance.fallos["v1"] = RuntimeError()
    evento = bateria()
    assert l2.detect(evento, bateria(vehicle_id="v2")) == [0]
    del l2.maintenance.fallos["v1"]
    assert l2.detect(evento) == []
    assert set(l2.maintenance.orders) == {"v1", "v2"}


def test_si_mantenimiento_no_responde_se_reintenta_todo_lo_pendiente(l2):
    l2.maintenance.fallos["v2"] = MaintenanceUnavailable()
    eventos = [bateria(vehicle_id=f"v{i}") for i in (1, 2, 3)]
    assert l2.detect(*eventos) == [1, 2]
    assert l2.maintenance.llamadas == 2  # con v3 ya no insiste
    l2.maintenance.fallos.clear()
    assert l2.detect(*eventos) == []
    assert set(l2.maintenance.orders) == {"v1", "v2", "v3"} and l2.maintenance.notices == []


def test_si_la_lambda_muere_a_mitad_el_aviso_no_se_pierde(l2):
    evento = bateria()
    l2.processed.try_start(evento.event_id)  # y muere aquí
    assert l2.detect(evento) == [0]
    l2.clock.advance(timedelta(seconds=61))
    assert l2.detect(evento) == []
    assert "v1" in l2.maintenance.orders


def test_cada_aviso_conserva_su_id_de_correlacion(l2):
    eventos = [new_event("VehicleBatteryLow", "telemetry", VEHICULO | {"vehicle_id": v}, str(uuid.uuid4()))
               for v in ("v1", "v2")]
    l2.detect(*eventos)
    assert l2.maintenance.correlation_ids == [e.correlation_id for e in eventos]
    assert get_correlation_id() is None


def test_los_logs_no_llevan_el_contenido_del_evento(l2, caplog):
    caplog.set_level(logging.DEBUG)
    l2.detect(incidencia(text="me llamo Ana"), incidencia("me llamo Ana"), "me llamo Ana",
              incidencia("MISSING", text="me llamo Ana"))
    assert len(caplog.records) == 4
    assert not any("Ana" in str(vars(record)) for record in caplog.records)
