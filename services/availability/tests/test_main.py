"""Tests del arranque: configuración, hilo del consumidor y ayudas de desarrollo.
Comando en test_state_machine.py."""

import threading
import time
import unittest

from fastapi.testclient import TestClient
from urbanmove_shared.adapters.factory import reset_memory_bus
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.config import ConfigError
from urbanmove_shared.envelope import new_event

import dev
from adapters.memory import InMemoryAvailabilityRepository
from api import create_app
from main import build_app, load_settings
from translation import VEHICLE_EVENTS, ZONE_EVENTS, to_vehicle_event, to_zone_limits

BICI = dev.VEHICLES[0][0]


def hilos_del_consumidor():
    return [h for h in threading.enumerate() if h.name == "consumer"]


class TestConfiguracion(unittest.TestCase):
    def test_backend_es_obligatorio(self):
        with self.assertRaisesRegex(ConfigError, "BACKEND"):
            load_settings({})

    def test_nombre_del_servicio_por_defecto(self):
        self.assertEqual(load_settings({"BACKEND": "memory"}).service_name, "availability")

    def test_aws_falla_al_arrancar_mientras_no_haya_adaptador(self):
        with self.assertRaises(NotImplementedError):
            build_app(load_settings({"BACKEND": "aws"}))

    def test_la_api_por_si_sola_no_tiene_rutas_de_desarrollo(self):
        cliente = TestClient(create_app(InMemoryAvailabilityRepository(), InMemoryBus()))
        self.assertEqual(cliente.post("/dev/events", json={}).status_code, 404)


class TestServicioEnMarcha(unittest.TestCase):
    def setUp(self):
        reset_memory_bus()
        self.addCleanup(reset_memory_bus)
        self.cliente = TestClient(build_app(load_settings({"BACKEND": "memory"})))
        self.cliente.__enter__()  # arranca el servicio; al salir, lo para
        self.addCleanup(self.cliente.__exit__, None, None, None)
        self.esperar(lambda: self.estado(dev.VEHICLES[-1][0]) == "AVAILABLE")

    def esperar(self, condicion, segundos=5):
        limite = time.monotonic() + segundos
        while not condicion():
            self.assertLess(time.monotonic(), limite, "el consumidor no ha aplicado el evento a tiempo")
            time.sleep(0.02)

    def estado(self, vehiculo):
        return self.cliente.get(f"/availability/vehicles/{vehiculo}").json().get("state")

    def test_datos_de_ejemplo(self):
        datos = self.cliente.get(f"/availability/zones/{dev.TRIANA}/parking").json()
        self.assertEqual(datos["parked"], {"bike": 3, "scooter": 1})
        self.assertEqual(datos["full"], {"bike": True, "scooter": False})

    def test_un_evento_enviado_cambia_el_estado(self):
        r = self.cliente.post(
            "/dev/events", json={"event_type": "VehicleReserved", "data": {"vehicle_id": BICI}}
        )
        self.assertEqual(r.status_code, 202)
        self.esperar(lambda: self.estado(BICI) == "RESERVED")

    def test_evento_mal_formado_da_422(self):
        r = self.cliente.post("/dev/events", json={"event_type": "no es valido", "data": {}})
        self.assertEqual(r.status_code, 422)


class TestEjemplosDeDocs(unittest.TestCase):
    def test_hay_un_ejemplo_valido_de_cada_evento(self):
        self.assertEqual(set(dev.EXAMPLES), VEHICLE_EVENTS | ZONE_EVENTS)
        for tipo, ejemplo in dev.EXAMPLES.items():
            with self.subTest(tipo=tipo):
                traducir = to_zone_limits if tipo in ZONE_EVENTS else to_vehicle_event
                traducir(new_event(tipo, dev.SOURCE, ejemplo["value"]["data"]))  # no lanza InvalidEvent

    def test_salen_en_la_documentacion(self):
        reset_memory_bus()
        self.addCleanup(reset_memory_bus)
        openapi = build_app(load_settings({"BACKEND": "memory"})).openapi()
        cuerpo = openapi["paths"]["/dev/events"]["post"]["requestBody"]["content"]["application/json"]
        self.assertEqual(list(cuerpo["examples"]), list(dev.EXAMPLES))


class TestParada(unittest.TestCase):
    def test_al_apagar_termina_el_consumidor(self):
        reset_memory_bus()
        self.addCleanup(reset_memory_bus)
        with TestClient(build_app(load_settings({"BACKEND": "memory"}))):
            self.assertEqual(len(hilos_del_consumidor()), 1)
        self.assertEqual(hilos_del_consumidor(), [])


if __name__ == "__main__":
    unittest.main()
