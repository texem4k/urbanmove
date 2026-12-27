"""Tests del arranque de Zonas. Comando en test_api.py."""
import unittest

from fastapi.testclient import TestClient
from urbanmove_shared.config import ConfigError

from main import build_app, load_settings


class TestArranque(unittest.TestCase):
    def test_backend_es_obligatorio(self):
        with self.assertRaisesRegex(ConfigError, "BACKEND"):
            load_settings({})

    def test_aws_falla_al_arrancar_mientras_no_haya_adaptador(self):
        with self.assertRaises(NotImplementedError):
            build_app(load_settings({"BACKEND": "aws"}))

    def test_en_memoria_crea_y_devuelve_una_zona(self):
        cliente = TestClient(build_app(load_settings({"BACKEND": "memory"})))
        cuerpo = {"name": "Triana", "capacity": 5, "operating_area": {"x": -15.41, "y": 28.1, "radius_m": 300}}
        r = cliente.post("/zones", json=cuerpo)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(cliente.get(r.headers["Location"]).json(), r.json())


if __name__ == "__main__":
    unittest.main()
