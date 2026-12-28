r"""Tests de la API HTTP del servicio de Zonas.

Usan fastapi.testclient.TestClient con los adaptadores en memoria de adapters/memory.py.
Ejecutar en PowerShell, desde `urbanmove/`:

    $env:PYTHONPATH = "services\zones;shared"; $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe -m unittest discover -s services\zones\tests -v
"""
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from adapters.memory import InMemoryParkingOccupancy, InMemoryZoneRepository
from api import create_app
from domain.events import ZONE_CREATED, ZONE_UPDATED
from domain.zone import Zone
from ports import StoredZone
from test_zones import AREA, BIKE, SCOOTER, zona

AREA_JSON = {"x": -15.4134, "y": 28.1235, "radius_m": 500.0}


def cuerpo(nombre="Centro", capacidad=10, **extra) -> dict:
    """Cuerpo válido de POST /zones; `extra` añade o sustituye campos."""
    return {"name": nombre, "capacity": capacidad, "operating_area": AREA_JSON, **extra}


def zona_json(z: Zone, max_por_tipo: int) -> dict:
    return {"id": str(z.id), "name": z.name, "capacity": z.capacity, "active": z.active,
            "operating_area": AREA_JSON,
            "parking_restrictions": {"max_per_vehicle_type": max_por_tipo}}


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryZoneRepository()
        self.ocupacion = InMemoryParkingOccupancy()
        self.client = TestClient(create_app(self.repo, self.ocupacion))

    def _guardar(self, nombre="Centro", capacidad=10, active=True) -> Zone:
        """Mete una zona directamente en el repositorio, sin pasar por save (no queda registro)."""
        z = zona(nombre, capacidad, active)
        self.repo.zones[z.id] = StoredZone(z, 1)
        return z


class TestHealth(ApiTestCase):
    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "ok"})


class TestCrear(ApiTestCase):
    def test_crear_devuelve_201_cuerpo_y_location(self):
        r = self.client.post("/zones", json=cuerpo())
        self.assertEqual(r.status_code, 201)
        datos = r.json()
        self.assertEqual(set(datos), {"id", "name", "capacity", "active", "operating_area",
                                      "parking_restrictions"})
        self.assertEqual((datos["name"], datos["capacity"], datos["active"]), ("Centro", 10, True))
        self.assertEqual(datos["operating_area"], AREA_JSON)
        self.assertEqual(datos["parking_restrictions"], {"max_per_vehicle_type": 6})
        self.assertEqual(str(UUID(datos["id"])), datos["id"])
        self.assertEqual(r.headers["Location"], f"/zones/{datos['id']}")

    def test_crear_guarda_una_vez_con_evento_zone_created(self):
        r = self.client.post("/zones", json=cuerpo())
        self.assertEqual(len(self.repo.save_calls), 1)
        z, eventos = self.repo.save_calls[0]
        self.assertEqual(str(z.id), r.json()["id"])
        self.assertEqual(z.operating_area, AREA)
        self.assertEqual([e.event_type for e in eventos], [ZONE_CREATED])

    def test_coordenadas_enteras_se_aceptan(self):
        r = self.client.post("/zones", json=cuerpo(operating_area={"x": -15, "y": 28, "radius_m": 500}))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["operating_area"], {"x": -15.0, "y": 28.0, "radius_m": 500.0})

    def test_datos_invalidos_del_dominio_dan_422_y_no_guardan(self):
        for body in [cuerpo(capacidad=-1), cuerpo(nombre=""), cuerpo(nombre="   "),
                     cuerpo(operating_area={"x": 200, "y": 0, "radius_m": 1}),
                     cuerpo(operating_area={"x": 0, "y": -91, "radius_m": 1}),
                     cuerpo(operating_area={"x": 0, "y": 0, "radius_m": 0})]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertIsInstance(r.json()["detail"], str)
                self.assertEqual(self.repo.save_calls, [])

    def test_tipos_incorrectos_dan_422_por_modo_estricto(self):
        for body in [cuerpo(capacity="10"), cuerpo(capacity=1.5), cuerpo(capacity=10.0),
                     cuerpo(capacity=True), cuerpo(name=123), cuerpo(name=None),
                     cuerpo(operating_area={"x": "1", "y": 0, "radius_m": 1}),
                     cuerpo(operating_area={"x": True, "y": 0, "radius_m": 1}),
                     cuerpo(operating_area=[0, 0, 1])]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])

    def test_campo_extra_da_422(self):
        for body in [cuerpo(active=False),
                     cuerpo(operating_area={**AREA_JSON, "z": 1})]:
            with self.subTest(body=body):
                r = self.client.post("/zones", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])

    def test_falta_un_campo_da_422(self):
        for body in [{"name": "A", "capacity": 1}, {"name": "A", "operating_area": AREA_JSON},
                     {"capacity": 1, "operating_area": AREA_JSON}, {},
                     cuerpo(operating_area={"x": 0, "y": 0})]:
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
        z = self._guardar()
        r = self.client.get(f"/zones/{z.id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), zona_json(z, 6))

    def test_obtener_inactiva_tambien_da_200(self):
        z = self._guardar(active=False)
        r = self.client.get(f"/zones/{z.id}")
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
        z = self._guardar()
        r = self.client.patch(f"/zones/{z.id}", json={"name": "Norte"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["name"], r.json()["capacity"]), ("Norte", 10))
        r = self.client.patch(f"/zones/{z.id}", json={"capacity": 3})
        self.assertEqual((r.json()["name"], r.json()["capacity"]), ("Norte", 3))
        self.assertEqual(r.json()["parking_restrictions"], {"max_per_vehicle_type": 2})
        self.assertEqual(r.json()["operating_area"], AREA_JSON)
        self.assertEqual(len(self.repo.save_calls), 2)
        self.assertEqual([e.event_type for e in self.repo.save_calls[0][1]], [ZONE_UPDATED])

    def test_vacio_y_null_no_cambian_ni_guardan(self):
        z = self._guardar()
        for body in [{}, {"name": None}, {"capacity": None}, {"name": None, "capacity": None}]:
            with self.subTest(body=body):
                r = self.client.patch(f"/zones/{z.id}", json=body)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json(), zona_json(z, 6))
                self.assertEqual(self.repo.save_calls, [])

    def test_capacidad_negativa_da_422_sin_guardar(self):
        z = self._guardar()
        r = self.client.patch(f"/zones/{z.id}", json={"capacity": -1})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone, z)

    def test_tipos_incorrectos_y_campos_extra_dan_422(self):
        z = self._guardar()
        for body in [{"capacity": "5"}, {"capacity": 1.5}, {"capacity": True}, {"name": 7},
                     {"active": False}]:
            with self.subTest(body=body):
                r = self.client.patch(f"/zones/{z.id}", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])

    def test_el_area_no_se_puede_cambiar_422(self):
        z = self._guardar()
        for body in [{"operating_area": {"x": 0, "y": 0, "radius_m": 1}},
                     {"operating_area": AREA_JSON},
                     {"name": "Norte", "operating_area": {"x": 0, "y": 0, "radius_m": 1}}]:
            with self.subTest(body=body):
                r = self.client.patch(f"/zones/{z.id}", json=body)
                self.assertEqual(r.status_code, 422)
                self.assertEqual(self.repo.save_calls, [])
                self.assertEqual(self.repo.get(z.id).zone, z)

    def test_bajar_capacidad_por_debajo_de_lo_aparcado_da_409(self):
        z = self._guardar(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 5, SCOOTER: 3}
        r = self.client.patch(f"/zones/{z.id}", json={"capacity": 7})
        self.assertEqual(r.status_code, 409)
        self.assertIsInstance(r.json()["detail"], str)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone, z)

    def test_bajar_capacidad_si_cabe_da_200(self):
        z = self._guardar(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 3, SCOOTER: 3}
        r = self.client.patch(f"/zones/{z.id}", json={"capacity": 6})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["capacity"], 6)

    def test_bajar_capacidad_sin_disponibilidad_da_503(self):
        z = self._guardar(capacidad=10)
        self.ocupacion.unavailable = True
        r = self.client.patch(f"/zones/{z.id}", json={"capacity": 5})
        self.assertEqual(r.status_code, 503)
        self.assertIsInstance(r.json()["detail"], str)
        self.assertEqual(self.repo.save_calls, [])

    def test_zona_inactiva_da_409(self):
        z = self._guardar(active=False)
        r = self.client.patch(f"/zones/{z.id}", json={"name": "Otro"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.repo.save_calls, [])

    def test_inexistente_da_404(self):
        r = self.client.patch(f"/zones/{uuid4()}", json={"name": "X"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.repo.save_calls, [])


class TestBaja(ApiTestCase):
    def test_baja_logica_con_evento_zone_updated(self):
        z = self._guardar()
        r = self.client.delete(f"/zones/{z.id}")
        self.assertEqual(r.status_code, 200)
        esperado = zona_json(z, 6)
        esperado["active"] = False
        self.assertEqual(r.json(), esperado)
        self.assertEqual(len(self.repo.save_calls), 1)
        self.assertEqual([e.event_type for e in self.repo.save_calls[0][1]], [ZONE_UPDATED])
        self.assertIn(z.id, self.repo.zones)  # no se borra

    def test_segunda_baja_da_200_sin_nuevo_save(self):
        z = self._guardar()
        self.client.delete(f"/zones/{z.id}")
        r = self.client.delete(f"/zones/{z.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIs(r.json()["active"], False)
        self.assertEqual(len(self.repo.save_calls), 1)

    def test_inexistente_da_404(self):
        r = self.client.delete(f"/zones/{uuid4()}")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.repo.save_calls, [])


class TestPeticionesSimultaneas(ApiTestCase):
    def test_si_la_zona_ha_cambiado_desde_que_se_cargo_da_409(self):
        for metodo, extra in [("PATCH", {"json": {"name": "Otro"}}), ("DELETE", {})]:
            with self.subTest(metodo=metodo):
                z = self._guardar()
                antigua = self.repo.get(z.id)
                cambiada = StoredZone(zona("Norte", id=z.id), antigua.version + 1)
                self.repo.zones[z.id] = cambiada
                with patch.object(self.repo, "get", return_value=antigua):
                    r = self.client.request(metodo, f"/zones/{z.id}", **extra)
                self.assertEqual(r.status_code, 409)
                self.assertIsInstance(r.json()["detail"], str)
                self.assertEqual(self.repo.get(z.id), cambiada)
                self.assertEqual(self.repo.save_calls, [])


class TestCorrelationId(ApiTestCase):
    CABECERA = "X-Correlation-Id"

    def _crear(self, headers=None):
        return self.client.post("/zones", json=cuerpo("A", 1), headers=headers or {})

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
