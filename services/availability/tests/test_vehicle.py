"""Tests del vehículo, el recuento por zona y los límites. Comando en test_state_machine.py."""

import unittest
from uuid import uuid4

from domain.occupancy import ZoneLimits, count
from domain.state_machine import (
    IllegalTransition,
    MaintenanceTask,
    OperationalStatus,
    VehicleEventType,
    VehicleState,
)
from domain.vehicle import (
    PARKED_STATES,
    InvalidVehicle,
    Vehicle,
    VehicleType,
    apply_event,
    register,
    relocate,
)

BIKE, SCOOTER = VehicleType.BIKE, VehicleType.SCOOTER
CENTRO, PUERTO = uuid4(), uuid4()


def vehiculo(estado="AVAILABLE", tipo=BIKE, zona=CENTRO, pendiente=False):
    estado = VehicleState(estado)
    return Vehicle(
        uuid4(), tipo, OperationalStatus(estado, pendiente), zona if estado in PARKED_STATES else None
    )


class TestVehicle(unittest.TestCase):
    def test_tiene_zona_si_y_solo_si_esta_aparcado(self):
        for estado in VehicleState:
            aparcado = estado.value in ("AVAILABLE", "RESERVED", "LOW_BATTERY")
            zona_incorrecta = None if aparcado else CENTRO
            with self.subTest(estado=estado), self.assertRaises(InvalidVehicle):
                Vehicle(uuid4(), BIKE, OperationalStatus(estado), zona_incorrecta)

    def test_tipos_incorrectos(self):
        disponible = OperationalStatus(VehicleState.AVAILABLE)
        for args in [("x", BIKE, disponible, CENTRO), (uuid4(), "bike", disponible, CENTRO),
                     (uuid4(), BIKE, disponible, "x")]:
            with self.subTest(args=args), self.assertRaises(InvalidVehicle):
                Vehicle(*args)

    def test_alta(self):
        v = register(uuid4(), SCOOTER, VehicleEventType.REGISTERED, CENTRO)
        self.assertEqual((v.status.state, v.zone_id), (VehicleState.AVAILABLE, CENTRO))

    def test_alta_sin_zona(self):
        with self.assertRaises(InvalidVehicle):
            register(uuid4(), BIKE, VehicleEventType.REGISTERED, None)

    def test_un_vehiculo_desconocido_solo_admite_el_alta(self):
        with self.assertRaises(IllegalTransition):
            register(uuid4(), BIKE, VehicleEventType.RESERVED, CENTRO)


class TestZonaAlAplicarEventos(unittest.TestCase):
    def test_en_un_viaje_no_tiene_zona(self):
        v = apply_event(vehiculo("RESERVED"), VehicleEventType.RIDE_STARTED, zone_id=CENTRO)
        self.assertIsNone(v.zone_id)

    def test_al_acabar_el_viaje_toma_la_zona_del_evento(self):
        v = apply_event(vehiculo("IN_USE"), VehicleEventType.RIDE_FINISHED, zone_id=PUERTO)
        self.assertEqual(v.zone_id, PUERTO)

    def test_al_acabar_con_bateria_baja_tambien_toma_la_zona(self):
        v = apply_event(vehiculo("IN_USE", pendiente=True), VehicleEventType.RIDE_FINISHED, zone_id=PUERTO)
        self.assertEqual((v.status.state, v.zone_id), (VehicleState.LOW_BATTERY, PUERTO))

    def test_al_volver_de_mantenimiento_toma_la_zona_del_evento(self):
        v = apply_event(vehiculo("READY_FOR_SERVICE"), VehicleEventType.RETURNED, zone_id=PUERTO)
        self.assertEqual(v.zone_id, PUERTO)

    def test_volver_a_la_calle_sin_zona_da_error(self):
        for estado, evento in [("IN_USE", VehicleEventType.RIDE_FINISHED), ("READY_FOR_SERVICE", VehicleEventType.RETURNED)]:
            with self.subTest(evento=evento), self.assertRaises(InvalidVehicle):
                apply_event(vehiculo(estado), evento)

    def test_si_sigue_aparcado_conserva_su_zona(self):
        for estado, evento in [
            ("AVAILABLE", VehicleEventType.RESERVED),
            ("RESERVED", VehicleEventType.RESERVATION_CANCELLED),
            ("AVAILABLE", VehicleEventType.BATTERY_LOW),
        ]:
            with self.subTest(evento=evento):
                self.assertEqual(apply_event(vehiculo(estado), evento, zone_id=PUERTO).zone_id, CENTRO)

    def test_al_retirarlo_pierde_la_zona(self):
        v = apply_event(vehiculo("LOW_BATTERY"), VehicleEventType.WITHDRAWN, zone_id=CENTRO)
        self.assertIsNone(v.zone_id)
        v = apply_event(v, VehicleEventType.MAINTENANCE_TASK_STARTED, task=MaintenanceTask.RECHARGE)
        self.assertEqual((v.status.state, v.zone_id), (VehicleState.CHARGING, None))

    def test_recolocar_cambia_la_zona_y_no_el_estado(self):
        for estado in ("AVAILABLE", "LOW_BATTERY"):
            with self.subTest(estado=estado):
                antes = vehiculo(estado)
                despues = relocate(antes, PUERTO)
                self.assertEqual((despues.zone_id, despues.status), (PUERTO, antes.status))

    def test_no_se_recoloca_reservado_en_uso_en_mantenimiento_ni_de_baja(self):
        for estado in VehicleState:
            if estado.value in ("AVAILABLE", "LOW_BATTERY"):
                continue
            with self.subTest(estado=estado), self.assertRaises(IllegalTransition):
                relocate(vehiculo(estado), PUERTO)

    def test_tras_el_mantenimiento_se_puede_recolocar(self):
        v = apply_event(vehiculo("READY_FOR_SERVICE"), VehicleEventType.RETURNED, zone_id=CENTRO)
        self.assertEqual(relocate(v, PUERTO).zone_id, PUERTO)


class TestOcupacion(unittest.TestCase):
    def ocupacion(self, bicis, patinetes):
        return count(CENTRO, [vehiculo() for _ in range(bicis)] + [vehiculo(tipo=SCOOTER) for _ in range(patinetes)])

    def test_zona_vacia(self):
        o = count(CENTRO, [])
        self.assertEqual((o.available, o.parked), ({BIKE: 0, SCOOTER: 0}, {BIKE: 0, SCOOTER: 0}))

    def test_cuenta_por_tipo_y_estado(self):
        o = count(CENTRO, [vehiculo(e) for e in VehicleState] + [vehiculo(tipo=SCOOTER), vehiculo(zona=PUERTO)])
        self.assertEqual(o.available, {BIKE: 1, SCOOTER: 1})
        self.assertEqual(o.parked, {BIKE: 3, SCOOTER: 1})

    def test_llena_por_tipo(self):
        limites = ZoneLimits(CENTRO, capacity=20, max_per_vehicle_type=12)
        o = self.ocupacion(12, 5)
        self.assertTrue(o.is_full(BIKE, limites))
        self.assertFalse(o.is_full(SCOOTER, limites))
        self.assertFalse(self.ocupacion(11, 5).is_full(BIKE, limites))

    def test_llena_por_capacidad_total(self):
        limites = ZoneLimits(CENTRO, capacity=10, max_per_vehicle_type=6)
        o = self.ocupacion(5, 5)
        self.assertTrue(o.is_full(BIKE, limites) and o.is_full(SCOOTER, limites))

    def test_por_encima_del_limite_sigue_llena(self):
        self.assertTrue(self.ocupacion(8, 0).is_full(BIKE, ZoneLimits(CENTRO, 10, 6)))

    def test_zona_de_baja_no_admite_vehiculos(self):
        self.assertTrue(self.ocupacion(0, 0).is_full(BIKE, ZoneLimits(CENTRO, 10, 6, active=False)))


if __name__ == "__main__":
    unittest.main()
