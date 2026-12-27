"""Tests del arranque de Zonas. Comando en test_api.py."""
import unittest

from fastapi.testclient import TestClient
from urbanmove_shared.config import ConfigError

import dev
from main import build_app, load_settings

# Puerto en el que no escucha nadie: hace de Disponibilidad caída.
SIN_DISPONIBILIDAD = {"BACKEND": "memory", "AVAILABILITY_URL": "http://127.0.0.1:9"}


class TestArranque(unittest.TestCase):
    def test_backend_es_obligatorio(self):
        with self.assertRaisesRegex(ConfigError, "BACKEND"):
            load_settings({})

    def test_aws_falla_al_arrancar_mientras_no_haya_adaptador(self):
        with self.assertRaises(NotImplementedError):
            build_app({"BACKEND": "aws"})

    def test_en_memoria_trae_zonas_de_ejemplo_y_crea_otras(self):
        cliente = TestClient(build_app(SIN_DISPONIBILIDAD))
        self.assertEqual([z["name"] for z in cliente.get("/zones").json()], ["Triana", "Vegueta"])
        cuerpo = {"name": "Schamann", "capacity": 5, "operating_area": {"x": -15.43, "y": 28.11, "radius_m": 300}}
        r = cliente.post("/zones", json=cuerpo)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(cliente.get(r.headers["Location"]).json(), r.json())

    def test_sin_disponibilidad_solo_falla_bajar_la_capacidad(self):
        cliente = TestClient(build_app(SIN_DISPONIBILIDAD))
        ruta = f"/zones/{dev.TRIANA}"
        self.assertEqual(cliente.patch(ruta, json={"name": "Triana Norte", "capacity": 8}).status_code, 200)
        with self.assertLogs("adapters.availability_http", "WARNING"):
            self.assertEqual(cliente.patch(ruta, json={"capacity": 6}).status_code, 503)
        self.assertEqual(cliente.get(ruta).json()["capacity"], 8)


if __name__ == "__main__":
    unittest.main()
