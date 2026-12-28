"""Tests del adaptador HTTP de ocupación, con una Disponibilidad simulada. Comando en test_api.py."""
import unittest
from uuid import uuid4

import httpx
from urbanmove_shared.logging import set_correlation_id

from adapters.availability_http import HttpParkingOccupancy
from domain.zone import VehicleType
from ports import OccupancyUnavailable, ParkingOccupancy

ZONA = uuid4()


def adaptador(responder):
    return HttpParkingOccupancy("http://disponibilidad/", httpx.Client(transport=httpx.MockTransport(responder)))


class TestHttpParkingOccupancy(unittest.TestCase):
    def test_cumple_el_puerto(self):
        self.assertIsInstance(HttpParkingOccupancy("http://disponibilidad"), ParkingOccupancy)

    def test_pregunta_a_parking_y_devuelve_lo_aparcado_por_tipo(self):
        peticiones = []

        def responder(peticion):
            peticiones.append(peticion)
            return httpx.Response(200, json={"zone_id": str(ZONA), "parked": {"bike": 3, "scooter": 1}})

        correlation_id = set_correlation_id()
        self.assertEqual(
            adaptador(responder).parked_by_type(ZONA), {VehicleType.BIKE: 3, VehicleType.SCOOTER: 1}
        )
        [peticion] = peticiones
        self.assertEqual(str(peticion.url), f"http://disponibilidad/availability/zones/{ZONA}/parking")
        self.assertEqual(peticion.headers["X-Correlation-Id"], correlation_id)

    def test_si_no_hay_una_respuesta_valida_no_supone_que_esta_vacia(self):
        def caida(peticion):
            raise httpx.ConnectError("sin conexión")

        def lenta(peticion):
            raise httpx.ReadTimeout("tarda demasiado")

        casos = {
            "caída": caida,
            "lenta": lenta,
            "zona desconocida": lambda p: httpx.Response(404, json={"detail": "no existe la zona"}),
            "error interno": lambda p: httpx.Response(500),
            "no es JSON": lambda p: httpx.Response(200, text="<html>"),
            "sin parked": lambda p: httpx.Response(200, json={}),
            "parked no es un objeto": lambda p: httpx.Response(200, json={"parked": [1]}),
            "tipo desconocido": lambda p: httpx.Response(200, json={"parked": {"CAR": 1}}),
        }
        for nombre, responder in casos.items():
            with self.subTest(nombre), self.assertLogs("adapters.availability_http", "WARNING"):
                with self.assertRaises(OccupancyUnavailable):
                    adaptador(responder).parked_by_type(ZONA)


if __name__ == "__main__":
    unittest.main()
