r"""Tests de la API HTTP del servicio de Zonas.

Usan fastapi.testclient.TestClient con el FakeZoneRepository de test_zones.py.
Ejecutar en PowerShell, desde `urbanmove/`:

    $env:PYTHONPATH = "services\zones;shared"; $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe -m unittest discover -s services\zones\tests -v
"""
import unittest
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from api import create_app
from domain.events import ZONE_CREATED, ZONE_UPDATED
from domain.zone import Zone
from test_zones import FakeZoneRepository


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.repo = FakeZoneRepository()
        self.client = TestClient(create_app(self.repo))

    def _guardar(self, nombre="Centro", capacidad=10, active=True) -> Zone:
        """Mete una zona directamente en el repositorio, sin pasar por save (no queda registro)."""
        zona = Zone(name=nombre, capacity=capacidad, active=active)
        self.repo.zones[zona.id] = zona
        return zona


class TestHealth(ApiTestCase):
    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "ok"})


class TestCrear(ApiTestCase):
    def test_crear_devuelve_201_cuerpo_y_location(self):
        r = self.client.post("/zones", json={"name": "Centro", "capacity": 10})
        self.assertEqual(r.status_code, 201)
        cuerpo = r.json()
        self.assertEqual(set(cuerpo), {"id", "name", "capacity", "active"})
        self.assertEqual((cuerpo["name"], cuerpo["capacity"], cuerpo["active"]), ("Centro", 10, True))
        self.assertEqual(str(UUID(cuerpo["id"])), cuerpo["id"])
        self.assertEqual(r.headers["Location"], f"/zones/{cuerpo['id']}")

    def test_crear_guarda_una_vez_con_evento_zone_created(self):
        r = self.client.post("/zones", json={"name": "Centro", "capacity": 10})
        self.assertEqual(len(self.repo.save_calls), 1)
        zona, eventos = self.repo.save_calls[0]
        self.assertEqual(str(zona.id), r.json()["id"])
        self.assertEqual([e.event_type for e in eventos], [ZONE_CREATED])

    def test_datos_invalidos_del_dominio_dan_422_y_no_guardan(self):
        for body in [{"name": "Centro", "capacity": -1}, {"name": "", "capacity": 1},
                     {"name": "   ", "capacity": 1}]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertIsInstance(r.json()["detail"], str)
                self.assertEqual(self.repo.save_calls, [])

    def test_tipos_incorrectos_dan_422_por_modo_estricto(self):
        for body in [{"name": "A", "capacity": "10"}, {"name": "A", "capacity": 1.5},
                     {"name": "A", "capacity": 10.0}, {"name": "A", "capacity": True},
                     {"name": 123, "capacity": 1}, {"name": None, "capacity": 1}]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])

    def test_campo_extra_da_422(self):
        r = self.client.post("/zones", json={"name": "A", "capacity": 1, "active": False})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.repo.save_calls, [])

    def test_falta_un_campo_da_422(self):
        for body in [{"name": "A"}, {"capacity": 1}, {}]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])


class TestListar(ApiTestCase):
    def test_lista_vacia(self):
        r = self.client.get("/zones")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [])

    def test_por_defecto_devuelve_todas_incluidas_inactivas(self):
        activa = self._guardar("Activa")
        inactiva = self._guardar("Inactiva", active=False)
        r = self.client.get("/zones")
        self.assertEqual(r.status_code, 200)
        self.assertEqual({z["id"] for z in r.json()}, {str(activa.id), str(inactiva.id)})

    def test_only_active_true_devuelve_solo_activas(self):
        activa = self._guardar("Activa")
        self._guardar("Inactiva", active=False)
        for url in ["/zones?only_active=true", "/zones?only_active=1"]:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual([z["id"] for z in r.json()], [str(activa.id)])

    def test_only_active_false_devuelve_solo_inactivas(self):
        self._guardar("Activa")
        inactiva = self._guardar("Inactiva", active=False)
        for url in ["/zones?only_active=false", "/zones?only_active=0"]:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertEqual([z["id"] for z in r.json()], [str(inactiva.id)])

    def test_only_active_no_booleano_da_422(self):
        self.assertEqual(self.client.get("/zones?only_active=quizas").status_code, 422)


class TestObtener(ApiTestCase):
    def test_obtener_existente(self):
        zona = self._guardar()
        r = self.client.get(f"/zones/{zona.id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"id": str(zona.id), "name": "Centro", "capacity": 10, "active": True})

    def test_obtener_inactiva_tambien_da_200(self):
        zona = self._guardar(active=False)
        r = self.client.get(f"/zones/{zona.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIs(r.json()["active"], False)

    def test_inexistente_da_404(self):
        r = self.client.get(f"/zones/{uuid4()}")
        self.assertEqual(r.status_code, 404)
        self.assertIsInstance(r.json()["detail"], str)

    def test_id_no_uuid_da_422(self):
        self.assertEqual(self.client.get("/zones/no-es-uuid").status_code, 422)


class TestActualizar(ApiTestCase):
    def test_cambia_solo_lo_enviado(self):
        zona = self._guardar()
        r = self.client.patch(f"/zones/{zona.id}", json={"name": "Norte"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["name"], r.json()["capacity"]), ("Norte", 10))
        r = self.client.patch(f"/zones/{zona.id}", json={"capacity": 3})
        self.assertEqual((r.json()["name"], r.json()["capacity"]), ("Norte", 3))
        self.assertEqual(len(self.repo.save_calls), 2)
        self.assertEqual([e.event_type for e in self.repo.save_calls[0][1]], [ZONE_UPDATED])

    def test_vacio_y_null_no_cambian_ni_guardan(self):
        zona = self._guardar()
        for body in [{}, {"name": None}, {"capacity": None}, {"name": None, "capacity": None}]:
            with self.subTest(body=body):
                r = self.client.patch(f"/zones/{zona.id}", json=body)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json(), {"id": str(zona.id), "name": "Centro", "capacity": 10, "active": True})
                self.assertEqual(self.repo.save_calls, [])

    def test_capacidad_negativa_da_422_sin_guardar(self):
        zona = self._guardar()
        r = self.client.patch(f"/zones/{zona.id}", json={"capacity": -1})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(zona.id), zona)

    def test_tipos_incorrectos_y_campos_extra_dan_422(self):
        zona = self._guardar()
        for body in [{"capacity": "5"}, {"capacity": 1.5}, {"capacity": True}, {"name": 7},
                     {"active": False}]:
            with self.subTest(body=body):
                r = self.client.patch(f"/zones/{zona.id}", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])

    def test_zona_inactiva_da_409(self):
        zona = self._guardar(active=False)
        r = self.client.patch(f"/zones/{zona.id}", json={"name": "Otro"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.repo.save_calls, [])

    def test_inexistente_da_404(self):
        r = self.client.patch(f"/zones/{uuid4()}", json={"name": "X"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.repo.save_calls, [])


class TestBaja(ApiTestCase):
    def test_baja_logica_con_evento_zone_updated(self):
        zona = self._guardar()
        r = self.client.delete(f"/zones/{zona.id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"id": str(zona.id), "name": "Centro", "capacity": 10, "active": False})
        self.assertEqual(len(self.repo.save_calls), 1)
        self.assertEqual([e.event_type for e in self.repo.save_calls[0][1]], [ZONE_UPDATED])
        self.assertIn(zona.id, self.repo.zones)  # no se borra

    def test_segunda_baja_da_200_sin_nuevo_save(self):
        zona = self._guardar()
        self.client.delete(f"/zones/{zona.id}")
        r = self.client.delete(f"/zones/{zona.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIs(r.json()["active"], False)
        self.assertEqual(len(self.repo.save_calls), 1)

    def test_inexistente_da_404(self):
        r = self.client.delete(f"/zones/{uuid4()}")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.repo.save_calls, [])


class TestCorrelationId(ApiTestCase):
    CABECERA = "X-Correlation-Id"

    def _crear(self, headers=None):
        return self.client.post("/zones", json={"name": "A", "capacity": 1}, headers=headers or {})

    def _evento_guardado(self):
        return self.repo.save_calls[-1][1][0]

    def test_cabecera_valida_se_devuelve_y_llega_al_evento(self):
        cid = str(uuid4())
        r = self._crear({self.CABECERA: cid})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.headers[self.CABECERA], cid)
        self.assertEqual(self._evento_guardado().correlation_id, cid)

    def test_uuid_en_mayusculas_se_normaliza(self):
        cid = str(uuid4())
        r = self._crear({self.CABECERA: cid.upper()})
        self.assertEqual(r.headers[self.CABECERA], cid)
        self.assertEqual(self._evento_guardado().correlation_id, cid)

    def test_cabecera_invalida_genera_uno_nuevo_sin_dar_500(self):
        for valor in ["basura", "123", "no-es-un-uuid-0000"]:
            with self.subTest(valor=valor):
                r = self._crear({self.CABECERA: valor})
                self.assertEqual(r.status_code, 201)
                nuevo = r.headers[self.CABECERA]
                self.assertNotEqual(nuevo, valor)
                self.assertEqual(str(UUID(nuevo)), nuevo)
                self.assertEqual(self._evento_guardado().correlation_id, nuevo)

    def test_sin_cabecera_se_genera(self):
        r = self._crear()
        nuevo = r.headers[self.CABECERA]
        self.assertEqual(str(UUID(nuevo)), nuevo)
        self.assertEqual(self._evento_guardado().correlation_id, nuevo)

    def test_peticiones_seguidas_no_comparten_id(self):
        a = self._crear().headers[self.CABECERA]
        b = self._crear().headers[self.CABECERA]
        self.assertNotEqual(a, b)
        self.assertEqual([c[1][0].correlation_id for c in self.repo.save_calls], [a, b])

    def test_la_cabecera_tambien_va_en_respuestas_de_error(self):
        cid = str(uuid4())
        for r in [self.client.get(f"/zones/{uuid4()}", headers={self.CABECERA: cid}),
                  self.client.get("/zones/no-uuid", headers={self.CABECERA: cid})]:
            self.assertEqual(r.headers[self.CABECERA], cid)


if __name__ == "__main__":
    unittest.main()
