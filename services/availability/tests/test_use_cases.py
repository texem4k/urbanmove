"""Tests de los casos de uso, con el repositorio y el bus en memoria. Comando en test_state_machine.py."""

import sys
import unittest
from threading import Event, Thread
from uuid import uuid4

from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus

from adapters.memory import InMemoryAvailabilityRepository
from domain.events import VehicleEvent
from domain.occupancy import ZoneLimits
from domain.state_machine import IllegalTransition, VehicleEventType, VehicleState
from domain.vehicle import InvalidVehicle, VehicleType
from ports import AvailabilityRepository, ConcurrentUpdate
from use_cases import AvailabilityUseCases, VehicleNotFound, ZoneNotFound

BIKE, SCOOTER = VehicleType.BIKE, VehicleType.SCOOTER
CENTRO, PUERTO = uuid4(), uuid4()


class Base(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryAvailabilityRepository()
        self.bus = InMemoryBus()
        self.casos = AvailabilityUseCases(self.repo, self.bus)
        self.bici = uuid4()

    def evento(self, tipo, vehiculo=None, **datos):
        return VehicleEvent(str(uuid4()), VehicleEventType(tipo), str(uuid4()), vehiculo or self.bici, **datos)

    def aplicar(self, tipo, vehiculo=None, **datos):
        evento = self.evento(tipo, vehiculo, **datos)
        self.casos.apply_vehicle_event(evento)
        return evento

    def alta(self, vehiculo=None, tipo=BIKE, zona=CENTRO):
        return self.aplicar("VehicleRegistered", vehiculo, vehicle_type=tipo, zone_id=zona)

    def estado_y_zona(self):
        v = self.casos.get_vehicle(self.bici)
        return v.status.state, v.zone_id


class TestEventosDeVehiculo(Base):
    def test_el_repositorio_en_memoria_cumple_el_puerto(self):
        self.assertIsInstance(self.repo, AvailabilityRepository)

    def test_alta(self):
        evento = self.alta()
        self.assertEqual(self.estado_y_zona(), (VehicleState.AVAILABLE, CENTRO))
        [emitido] = self.repo.outbox
        self.assertEqual((emitido.event_type, emitido.source), ("AvailabilityChanged", "availability"))
        self.assertEqual(emitido.correlation_id, evento.correlation_id)
        self.assertEqual(
            emitido.data,
            {
                "vehicle_id": str(self.bici),
                "vehicle_type": "bike",
                "state": "AVAILABLE",
                "previous_state": None,
                "zone_id": str(CENTRO),
                "previous_zone_id": None,
            },
        )

    def test_al_empezar_un_viaje_el_evento_dice_de_que_zona_sale(self):
        self.alta()
        self.aplicar("VehicleReserved")
        self.aplicar("RideStarted")
        datos = self.repo.outbox[-1].data
        self.assertEqual((datos["previous_state"], datos["state"]), ("RESERVED", "IN_USE"))
        self.assertEqual((datos["previous_zone_id"], datos["zone_id"]), (str(CENTRO), None))

    def test_evento_repetido_se_aplica_una_vez(self):
        self.alta()
        reserva = self.aplicar("VehicleReserved")
        self.casos.apply_vehicle_event(reserva)  # sin el control sería una transición ilegal
        self.assertEqual(len(self.repo.outbox), 2)
        self.assertEqual(self.repo.vehicles[self.bici].version, 2)

    def test_aviso_de_bateria_pendiente_se_guarda_pero_no_se_emite(self):
        self.alta()
        self.aplicar("VehicleReserved")
        aviso = self.aplicar("VehicleBatteryLow")
        self.assertEqual(len(self.repo.outbox), 2)
        self.assertIn(aviso.event_id, self.repo.processed)
        self.aplicar("ReservationCancelled")
        self.assertEqual(self.estado_y_zona(), (VehicleState.LOW_BATTERY, CENTRO))

    def test_recolocacion(self):
        self.alta()
        self.aplicar("RelocationOrderCompleted", zone_id=PUERTO)
        self.assertEqual(self.estado_y_zona(), (VehicleState.AVAILABLE, PUERTO))
        self.assertEqual(self.repo.outbox[-1].data["previous_zone_id"], str(CENTRO))

    def test_si_falla_no_se_guarda_nada(self):
        self.alta()
        for error, evento in [
            (IllegalTransition, self.evento("RideFinished", zone_id=PUERTO)),
            (InvalidVehicle, self.evento("RelocationOrderCompleted")),  # sin zona
            (IllegalTransition, self.evento("VehicleReserved", uuid4())),  # vehículo desconocido
            (InvalidVehicle, self.evento("VehicleRegistered", uuid4(), zone_id=CENTRO)),  # sin tipo
        ]:
            with self.subTest(evento=evento.event_type), self.assertRaises(error):
                self.casos.apply_vehicle_event(evento)
            self.assertNotIn(evento.event_id, self.repo.processed)
        self.assertEqual((len(self.repo.vehicles), len(self.repo.outbox)), (1, 1))

    def test_eventos_desordenados_se_arreglan_al_reintentar(self):
        self.alta()
        cancelacion = self.evento("ReservationCancelled")
        with self.assertRaises(IllegalTransition):
            self.casos.apply_vehicle_event(cancelacion)
        self.aplicar("VehicleReserved")
        self.casos.apply_vehicle_event(cancelacion)
        self.assertEqual(self.estado_y_zona(), (VehicleState.AVAILABLE, CENTRO))

    def test_dos_cambios_a_la_vez_uno_falla(self):
        self.alta()
        cargado = self.repo.get_vehicle(self.bici)
        self.aplicar("VehicleReserved")  # otro proceso se adelanta
        with self.assertRaises(ConcurrentUpdate):
            self.repo.save_vehicle(
                cargado.vehicle, expected_version=cargado.version, processed_event_id="x", events=[]
            )
        self.assertEqual(self.estado_y_zona()[0], VehicleState.RESERVED)
        self.assertNotIn("x", self.repo.processed)


class TestVehiculosPorZona(Base):
    def en_zona(self, zona):
        return [v.id for v in self.repo.list_by_zone(zona)]

    def test_el_vehiculo_cambia_de_grupo_al_moverse(self):
        self.alta()
        self.assertEqual((self.en_zona(CENTRO), self.en_zona(PUERTO)), ([self.bici], []))
        self.aplicar("RelocationOrderCompleted", zone_id=PUERTO)
        self.assertEqual((self.en_zona(CENTRO), self.en_zona(PUERTO)), ([], [self.bici]))
        self.aplicar("VehicleReserved")
        [guardado] = self.repo.list_by_zone(PUERTO)
        self.assertEqual(guardado.status.state, VehicleState.RESERVED)  # el grupo tiene el estado nuevo
        self.aplicar("RideStarted")
        self.assertEqual((self.en_zona(CENTRO), self.en_zona(PUERTO)), ([], []))
        self.aplicar("RideFinished", zone_id=CENTRO)
        self.assertEqual((self.en_zona(CENTRO), self.en_zona(PUERTO)), ([self.bici], []))

    def test_consultar_mientras_llegan_eventos_no_falla(self):
        errores, terminado = [], Event()

        def consultar():
            while not terminado.is_set():
                try:
                    self.repo.list_by_zone(CENTRO)
                except RuntimeError as error:  # el diccionario cambia mientras se recorre
                    errores.append(error)
                    return

        intervalo = sys.getswitchinterval()
        sys.setswitchinterval(1e-5)  # alterna los hilos muy a menudo, para forzar el choque
        self.addCleanup(sys.setswitchinterval, intervalo)
        hilos = [Thread(target=consultar) for _ in range(2)]
        for hilo in hilos:
            hilo.start()
        try:
            for _ in range(500):
                self.alta(uuid4())
        finally:
            terminado.set()
            for hilo in hilos:
                hilo.join()
        self.assertEqual(errores, [])
        self.assertEqual(len(self.en_zona(CENTRO)), 500)


class TestLimitesDeZona(Base):
    def limites(self, capacidad):
        return ZoneLimits(CENTRO, capacidad, capacidad)

    def capacidad(self):
        return self.casos.get_parking(CENTRO).limits.capacity

    def test_se_ignora_el_evento_mas_antiguo(self):
        self.casos.apply_zone_event(self.limites(30), "2026-12-25T10:00:05Z")
        self.casos.apply_zone_event(self.limites(20), "2026-12-25T10:00:01Z")
        self.assertEqual(self.capacidad(), 30)

    def test_se_aplica_el_mas_reciente_y_el_del_mismo_segundo(self):
        self.casos.apply_zone_event(self.limites(20), "2026-12-25T10:00:01Z")
        self.casos.apply_zone_event(self.limites(30), "2026-12-25T10:00:05Z")
        self.casos.apply_zone_event(self.limites(40), "2026-12-25T10:00:05Z")
        self.assertEqual(self.capacidad(), 40)


class TestLog(Base):
    def test_evento_aplicado_y_repetido(self):
        self.alta()
        with self.assertLogs("use_cases", "INFO") as registro:
            reserva = self.aplicar("VehicleReserved")
            self.casos.apply_vehicle_event(reserva)
        self.assertEqual(
            [r.getMessage() for r in registro.records],
            [
                "evento aplicado: VehicleReserved, AVAILABLE -> RESERVED",
                "evento repetido, ya aplicado: VehicleReserved",
            ],
        )
        for linea in registro.records:
            self.assertEqual((linea.vehicle_id, linea.event_id), (str(self.bici), reserva.event_id))

    def test_si_no_se_guarda_no_dice_que_se_aplico(self):
        def choque(*args, **kwargs):
            raise ConcurrentUpdate("otro proceso se ha adelantado")

        self.repo.save_vehicle = choque
        with self.assertNoLogs("use_cases", "INFO"), self.assertRaises(ConcurrentUpdate):
            self.alta()

    def test_limites_de_zona(self):
        with self.assertLogs("use_cases", "INFO") as registro:
            self.casos.apply_zone_event(ZoneLimits(CENTRO, 30, 18), "2026-12-25T10:00:05Z")
            self.casos.apply_zone_event(ZoneLimits(CENTRO, 20, 12), "2026-12-25T10:00:01Z")
        self.assertEqual(
            [(r.getMessage(), r.capacity) for r in registro.records],
            [("límites de zona actualizados", 30), ("evento de zona atrasado, ignorado", 20)],
        )


class TestConsultas(Base):
    def setUp(self):
        super().setUp()
        self.casos.apply_zone_event(ZoneLimits(CENTRO, 10, 6), "2026-12-25T10:00:00Z")
        self.alta()
        self.alta(uuid4(), SCOOTER)
        self.alta(uuid4(), SCOOTER, PUERTO)
        self.aplicar("VehicleReserved")

    def test_anotar_busqueda_publica_la_demanda(self):
        self.casos.record_search(CENTRO, self.casos.get_parking(CENTRO).occupancy)
        [(topico, evento)] = self.bus.published
        self.assertEqual((topico, evento.event_type), ("interactions", "AvailabilitySearched"))
        self.assertEqual(
            evento.data,
            {"zone_id": str(CENTRO), "results_count": 1, "available": {"bike": 0, "scooter": 1}},
        )

    def test_consultar_aparcamiento_no_cuenta_como_demanda(self):
        self.assertEqual(self.casos.get_parking(CENTRO).occupancy.parked, {BIKE: 1, SCOOTER: 1})
        self.assertEqual(self.bus.published, [])

    def test_si_no_se_puede_publicar_la_busqueda_se_anota_en_el_log(self):
        class PublicadorRoto:
            def publish(self, topic, envelope):
                raise ConnectionError("SNS no responde")

        casos = AvailabilityUseCases(self.repo, PublicadorRoto())
        with self.assertLogs("use_cases", "WARNING"):
            casos.record_search(CENTRO, casos.get_parking(CENTRO).occupancy)

    def test_zona_o_vehiculo_desconocidos(self):
        with self.assertRaises(ZoneNotFound):
            self.casos.get_parking(uuid4())
        with self.assertRaises(VehicleNotFound):
            self.casos.get_vehicle(uuid4())
        self.assertEqual(self.bus.published, [])


if __name__ == "__main__":
    unittest.main()
