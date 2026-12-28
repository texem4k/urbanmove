"""Tests del traductor y del consumidor, con el bus en memoria. Comando en test_state_machine.py."""

import unittest
from threading import Event
from uuid import UUID, uuid4

from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import get_correlation_id

from adapters.memory import InMemoryAvailabilityRepository
from consumer import AvailabilityConsumer
from domain.occupancy import ZoneLimits
from domain.state_machine import MaintenanceTask, VehicleState
from domain.vehicle import VehicleType
from translation import VEHICLE_EVENTS, InvalidEvent, to_vehicle_event, to_zone_limits
from use_cases import AvailabilityUseCases

CENTRO, PUERTO = str(uuid4()), str(uuid4())
BICI = str(uuid4())


def evento(tipo, **data):
    return new_event(tipo, "test", {"vehicle_id": BICI, **data})


def datos_de_zona(**cambios):
    """Mismo `data` que publica Zonas (services/zones/domain/events.py)."""
    return {
        "zone_id": CENTRO,
        "name": "Centro",
        "capacity": 10,
        "active": True,
        "operating_area": {"x": -15.4, "y": 28.1, "radius_m": 500.0},
        "parking_restrictions": {"max_per_vehicle_type": 6},
        **cambios,
    }


class TestTraductor(unittest.TestCase):
    def test_alta(self):
        sobre = evento("VehicleRegistered", vehicle_type="scooter", zone_id=CENTRO, modelo="X1")
        v = to_vehicle_event(sobre)
        self.assertEqual((v.event_id, v.correlation_id), (sobre.event_id, sobre.correlation_id))
        self.assertEqual((str(v.vehicle_id), v.vehicle_type, str(v.zone_id)), (BICI, VehicleType.SCOOTER, CENTRO))

    def test_tarea_de_mantenimiento(self):
        v = to_vehicle_event(evento("MaintenanceTaskStarted", task_type="RECHARGE"))
        self.assertEqual(v.task, MaintenanceTask.RECHARGE)

    def test_no_se_leen_los_campos_que_no_hacen_falta(self):
        v = to_vehicle_event(evento("VehicleReserved", vehicle_type="SCOOTER", zone_id="?"))
        self.assertEqual((v.vehicle_type, v.zone_id), (None, None))

    def test_eventos_de_vehiculo_incorrectos(self):
        for tipo, data, campo in [
            ("VehicleReserved", {"vehicle_id": None}, "vehicle_id"),
            ("VehicleReserved", {"vehicle_id": "x"}, "vehicle_id"),
            ("VehicleReserved", {"vehicle_id": 5}, "vehicle_id"),
            ("VehicleRegistered", {"zone_id": CENTRO}, "vehicle_type"),
            ("VehicleRegistered", {"zone_id": CENTRO, "vehicle_type": "SCOOTER"}, "vehicle_type"),
            ("RideFinished", {}, "zone_id"),
            ("VehicleReturnedToService", {}, "zone_id"),
            ("RelocationOrderCompleted", {}, "zone_id"),
            ("MaintenanceTaskStarted", {}, "task_type"),
        ]:
            with self.subTest(tipo=tipo, data=data), self.assertRaisesRegex(InvalidEvent, campo):
                to_vehicle_event(evento(tipo, **data))

    def test_zona(self):
        limites = to_zone_limits(new_event("ZoneCreated", "zones", datos_de_zona()))
        self.assertEqual((str(limites.zone_id), limites.capacity), (CENTRO, 10))
        self.assertEqual((limites.max_per_vehicle_type, limites.active), (6, True))
        self.assertIsInstance(limites, ZoneLimits)

    def test_eventos_de_zona_incorrectos(self):
        for cambios in [
            {"zone_id": "x"},
            {"capacity": "10"},
            {"capacity": True},
            {"capacity": -1},
            {"active": "false"},
            {"parking_restrictions": None},
            {"parking_restrictions": {}},
        ]:
            with self.subTest(cambios=cambios), self.assertRaises(InvalidEvent):
                to_zone_limits(new_event("ZoneUpdated", "zones", datos_de_zona(**cambios)))


class TestConsumidor(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryAvailabilityRepository()
        self.cola = InMemoryBus()
        self.casos = AvailabilityUseCases(self.repo, InMemoryBus())
        self.consumidor = AvailabilityConsumer(self.cola, self.casos)

    def enviar(self, *sobres):
        for sobre in sobres:
            self.cola.publish("domain", sobre)

    def reintentos(self):
        """Mensajes sin confirmar: los que SQS volvería a entregar."""
        self.cola.redeliver_unacked()
        return [d.envelope.event_type for d in self.cola.poll()]

    def estado(self):
        [guardado] = self.repo.vehicles.values()
        return guardado.vehicle.status.state

    def alta(self):
        return evento("VehicleRegistered", vehicle_type="bike", zone_id=CENTRO)

    def test_recorrido_completo_desde_la_cola(self):
        self.enviar(
            new_event("ZoneCreated", "zones", datos_de_zona()),
            self.alta(),
            evento("VehicleReserved"),
            evento("RideStarted"),
            evento("VehicleBatteryLow"),
            evento("RideFinished", zone_id=PUERTO),
            evento("VehicleWithdrawnForMaintenance"),
            evento("MaintenanceTaskStarted", task_type="RECHARGE"),
            evento("MaintenanceCompleted"),
            evento("VehicleReturnedToService", zone_id=CENTRO),
        )
        self.assertEqual(self.consumidor.process_batch(), 10)
        self.assertEqual(self.reintentos(), [])
        self.assertEqual(self.estado(), VehicleState.AVAILABLE)
        self.assertEqual(self.casos.get_parking(UUID(CENTRO)).occupancy.parked[VehicleType.BIKE], 1)

    def test_uno_que_falla_no_se_confirma_ni_detiene_a_los_demas(self):
        self.enviar(self.alta(), evento("RideFinished", zone_id=PUERTO), evento("VehicleReserved"))
        with self.assertLogs("consumer", "WARNING") as registro:
            self.consumidor.process_batch()
        self.assertEqual(self.estado(), VehicleState.RESERVED)
        self.assertEqual(self.reintentos(), ["RideFinished"])
        self.assertEqual(registro.records[0].event_type, "RideFinished")

    def test_desordenados_se_arreglan_en_el_reintento(self):
        self.enviar(self.alta(), evento("ReservationCancelled"), evento("VehicleReserved"))
        with self.assertLogs("consumer", "WARNING"):
            self.consumidor.process_batch()
        self.cola.redeliver_unacked()
        self.consumidor.process_batch()
        self.assertEqual(self.estado(), VehicleState.AVAILABLE)
        self.assertEqual(self.reintentos(), [])

    def test_repetido_se_confirma_y_se_aplica_una_vez(self):
        reserva = evento("VehicleReserved")
        self.enviar(self.alta(), reserva)
        self.consumidor.process_batch()
        self.enviar(reserva)
        self.consumidor.process_batch()
        self.assertEqual(self.reintentos(), [])
        self.assertEqual(len(self.repo.outbox), 2)

    def test_aviso_de_bateria_durante_la_carga_no_se_aplica_despues(self):
        self.enviar(
            self.alta(),
            evento("VehicleWithdrawnForMaintenance"),
            evento("MaintenanceTaskStarted", task_type="RECHARGE"),
            evento("VehicleBatteryLow"),
            evento("MaintenanceCompleted"),
            evento("VehicleReturnedToService", zone_id=CENTRO),
        )
        self.consumidor.process_batch()
        self.assertEqual(self.reintentos(), [])
        self.assertEqual(self.estado(), VehicleState.AVAILABLE)

    def test_datos_incorrectos_no_se_confirman(self):
        self.enviar(evento("VehicleRegistered", vehicle_type="SCOOTER", zone_id=CENTRO))
        with self.assertLogs("consumer", "WARNING"):
            self.consumidor.process_batch()
        self.assertEqual(self.reintentos(), ["VehicleRegistered"])

    def test_tipo_que_no_interesa_se_confirma_y_se_ignora(self):
        self.enviar(new_event("UserRegistered", "identity", {}))
        self.consumidor.process_batch()
        self.assertEqual(self.reintentos(), [])
        self.assertEqual(self.repo.vehicles, {})

    def test_error_inesperado_no_se_confirma(self):
        def sin_conexion(event_id):
            raise ConnectionError("DynamoDB no responde")

        self.repo.was_processed = sin_conexion
        self.enviar(self.alta())
        with self.assertLogs("consumer", "ERROR"):
            self.consumidor.process_batch()
        self.assertEqual(self.reintentos(), ["VehicleRegistered"])

    def test_el_correlation_id_del_evento_queda_en_el_contexto_del_log(self):
        alta = self.alta()
        self.enviar(alta)
        self.consumidor.process_batch()
        self.assertEqual(get_correlation_id(), alta.correlation_id)

    def test_run_sigue_tras_un_fallo_de_la_cola_y_para_al_pedirselo(self):
        parar = Event()
        cola, alta = self.cola, self.alta()

        class ColaInestable:
            lecturas = 0

            def poll(self, max_messages=10):
                self.lecturas += 1
                if self.lecturas == 1:
                    raise ConnectionError("SQS no responde")
                return cola.poll(max_messages)

            def ack(self, delivery):
                cola.ack(delivery)
                parar.set()

        self.enviar(alta)
        consumidor = AvailabilityConsumer(ColaInestable(), self.casos)
        consumidor.RETRY_SECONDS = consumidor.IDLE_SECONDS = 0
        with self.assertLogs("consumer", "ERROR"):
            consumidor.run(parar)
        self.assertEqual(self.estado(), VehicleState.AVAILABLE)

    def test_conoce_todos_los_eventos_de_la_tabla_del_plan(self):
        from test_state_machine import EVENTOS

        self.assertEqual(VEHICLE_EVENTS, {*EVENTOS, "RelocationOrderCompleted"})


if __name__ == "__main__":
    unittest.main()
