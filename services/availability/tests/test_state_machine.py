"""Tests de la máquina de estados de Disponibilidad.

Desde `urbanmove/`:
  $env:PYTHONPATH = "services\\availability;shared"; $env:PYTHONIOENCODING = "utf-8"
  .\\.venv\\Scripts\\python.exe -m unittest discover -s services\\availability\\tests -v
"""

import unittest
from itertools import product

from domain.state_machine import (
    IllegalTransition,
    MaintenanceTask,
    OperationalStatus,
    VehicleEventType,
    VehicleState,
    next_status,
)

# Copia a mano de la tabla de §4 del plan. No se importa la del código a propósito: si alguien
# cambia una sin la otra, estos tests fallan.
# (estados de partida, evento, tareas, estado final)
TABLA_DEL_PLAN = [
    ([None], "VehicleRegistered", [None], "AVAILABLE"),
    (["AVAILABLE"], "VehicleReserved", [None], "RESERVED"),
    (["RESERVED"], "ReservationCancelled", [None], "AVAILABLE"),
    (["RESERVED"], "ReservationExpired", [None], "AVAILABLE"),
    (["RESERVED"], "RideStarted", [None], "IN_USE"),
    (["IN_USE"], "RideFinished", [None], "AVAILABLE"),
    (["AVAILABLE", "LOW_BATTERY"], "VehicleBatteryLow", [None], "LOW_BATTERY"),
    (["RESERVED"], "VehicleBatteryLow", [None], "RESERVED"),
    (["IN_USE"], "VehicleBatteryLow", [None], "IN_USE"),
    (["WITHDRAWN"], "VehicleBatteryLow", [None], "WITHDRAWN"),
    (["CHARGING"], "VehicleBatteryLow", [None], "CHARGING"),
    (["REPAIRING"], "VehicleBatteryLow", [None], "REPAIRING"),
    (["RETIRED"], "VehicleBatteryLow", [None], "RETIRED"),
    (["AVAILABLE", "LOW_BATTERY"], "VehicleWithdrawnForMaintenance", [None], "WITHDRAWN"),
    (["WITHDRAWN"], "MaintenanceTaskStarted", ["RECHARGE"], "CHARGING"),
    (["WITHDRAWN"], "MaintenanceTaskStarted", ["REPAIR", "REVIEW"], "REPAIRING"),
    (["CHARGING", "REPAIRING"], "MaintenanceTaskStarted", ["REPAIR"], "REPAIRING"),
    (["CHARGING", "REPAIRING"], "MaintenanceCompleted", [None], "READY_FOR_SERVICE"),
    (["READY_FOR_SERVICE"], "VehicleReturnedToService", [None], "AVAILABLE"),
    (
        ["AVAILABLE", "LOW_BATTERY", "WITHDRAWN", "CHARGING", "REPAIRING", "READY_FOR_SERVICE"],
        "VehicleRetired",
        [None],
        "RETIRED",
    ),
]

LEGALES = {
    (origen, evento, tarea): final
    for origenes, evento, tareas, final in TABLA_DEL_PLAN
    for origen in origenes
    for tarea in tareas
}
ESTADOS = [None, *(e.value for e in VehicleState)]
EVENTOS = sorted({evento for _, evento, _, _ in TABLA_DEL_PLAN})
TAREAS = [None, *(t.value for t in MaintenanceTask)]


def situacion(estado, pendiente=False):
    return None if estado is None else OperationalStatus(VehicleState(estado), pendiente)


def aplicar(estado, evento, tarea=None, pendiente=False):
    return next_status(situacion(estado, pendiente), VehicleEventType(evento), tarea and MaintenanceTask(tarea))


class TestTabla(unittest.TestCase):
    def test_transiciones_legales(self):
        for (origen, evento, tarea), final in LEGALES.items():
            with self.subTest(origen=origen, evento=evento, tarea=tarea):
                self.assertEqual(aplicar(origen, evento, tarea).state, VehicleState(final))

    def test_todo_lo_demas_es_ilegal(self):
        for caso in product(ESTADOS, EVENTOS, TAREAS):
            if caso in LEGALES:
                continue
            with self.subTest(caso=caso), self.assertRaises(IllegalTransition):
                aplicar(*caso)

    def test_evento_que_no_cambia_el_estado(self):
        with self.assertRaises(IllegalTransition):
            aplicar("AVAILABLE", "RelocationOrderCompleted")

    def test_el_error_dice_evento_y_estado(self):
        with self.assertRaisesRegex(IllegalTransition, "RideStarted.*AVAILABLE"):
            aplicar("AVAILABLE", "RideStarted")


class TestBateriaBajaPendiente(unittest.TestCase):
    def test_el_aviso_se_anota_sin_cambiar_el_estado(self):
        for estado in ("RESERVED", "IN_USE"):
            with self.subTest(estado=estado):
                self.assertEqual(aplicar(estado, "VehicleBatteryLow"), situacion(estado, True))

    def test_repetir_el_aviso_no_cambia_nada(self):
        for estado in ("RESERVED", "IN_USE"):
            with self.subTest(estado=estado):
                self.assertEqual(
                    aplicar(estado, "VehicleBatteryLow", pendiente=True), situacion(estado, True)
                )

    def test_al_soltar_el_vehiculo_pasa_a_low_battery(self):
        for estado, evento in [
            ("RESERVED", "ReservationCancelled"),
            ("RESERVED", "ReservationExpired"),
            ("IN_USE", "RideFinished"),
        ]:
            with self.subTest(evento=evento):
                self.assertEqual(aplicar(estado, evento, pendiente=True), situacion("LOW_BATTERY"))

    def test_el_aviso_se_conserva_al_empezar_el_viaje(self):
        self.assertEqual(aplicar("RESERVED", "RideStarted", pendiente=True), situacion("IN_USE", True))

    def test_solo_reservado_o_en_uso_admiten_aviso_pendiente(self):
        for estado in VehicleState:
            if estado in (VehicleState.RESERVED, VehicleState.IN_USE):
                continue
            with self.subTest(estado=estado), self.assertRaises(ValueError):
                OperationalStatus(estado, low_battery_pending=True)


class TestRecorridos(unittest.TestCase):
    def test_ciclo_completo_con_recarga(self):
        actual = None
        for evento, tarea in [
            ("VehicleRegistered", None),
            ("VehicleReserved", None),
            ("VehicleBatteryLow", None),
            ("RideStarted", None),
            ("RideFinished", None),
            ("VehicleWithdrawnForMaintenance", None),
            ("MaintenanceTaskStarted", MaintenanceTask.RECHARGE),
            ("MaintenanceCompleted", None),
            ("VehicleReturnedToService", None),
        ]:
            actual = next_status(actual, VehicleEventType(evento), tarea)
        self.assertEqual(actual, situacion("AVAILABLE"))  # sin aviso pendiente tras recargar


if __name__ == "__main__":
    unittest.main()
