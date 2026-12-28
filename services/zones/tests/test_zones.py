r"""Tests del servicio de Zonas: dominio, eventos y casos de uso.

Este fichero solo usa la biblioteca estándar (unittest), pero la carpeta de tests incluye
test_api.py, que necesita FastAPI: se ejecuta con el intérprete del venv. En PowerShell, desde `urbanmove/`:

    $env:PYTHONPATH = "services\zones;shared"; $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe -m unittest discover -s services\zones\tests -v
"""
import dataclasses
import json
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from urbanmove_shared.envelope import Envelope

from adapters.memory import InMemoryParkingOccupancy, InMemoryZoneRepository
from domain.events import (
    SOURCE,
    ZONE_CREATED,
    ZONE_UPDATED,
    zone_created,
    zone_data,
    zone_updated,
)
from domain.zone import (
    CapacityBelowOccupancy,
    InvalidZone,
    OperatingArea,
    ParkingRestrictions,
    VehicleType,
    Zone,
    ZoneInactive,
    ZoneNotFound,
)
from ports import ConcurrentUpdate, OccupancyUnavailable, ParkingOccupancy, ZoneRepository
from use_cases import ZoneUseCases

BIKE, SCOOTER = VehicleType.BIKE, VehicleType.SCOOTER

# Centro de Las Palmas de Gran Canaria, 500 m de radio.
AREA = OperatingArea(x=-15.4134, y=28.1235, radius_m=500)


def zona(nombre="Centro", capacidad=10, active=True, **kwargs) -> Zone:
    kwargs.setdefault("operating_area", AREA)
    return Zone(name=nombre, capacity=capacidad, active=active, **kwargs)


class TestZone(unittest.TestCase):
    def test_creacion_valida(self):
        z = zona()
        self.assertEqual(z.name, "Centro")
        self.assertEqual(z.capacity, 10)
        self.assertTrue(z.active)
        self.assertEqual(z.operating_area, AREA)

    def test_id_uuid_por_defecto_y_distinto_entre_zonas(self):
        a = zona("A", 1)
        b = zona("B", 1)
        self.assertIsInstance(a.id, UUID)
        self.assertIsInstance(b.id, UUID)
        self.assertNotEqual(a.id, b.id)

    def test_capacidad_cero_es_valida(self):
        self.assertEqual(zona("A", 0).capacity, 0)

    def test_rechaza_nombre_invalido(self):
        for nombre in ["", "   ", "\t\n", None, 123, b"abc"]:
            with self.subTest(nombre=nombre):
                with self.assertRaises(InvalidZone):
                    zona(nombre, 1)

    def test_rechaza_capacidad_negativa(self):
        for capacidad in [-1, -100]:
            with self.subTest(capacidad=capacidad):
                with self.assertRaises(InvalidZone):
                    zona("A", capacidad)

    def test_rechaza_capacidad_no_entera(self):
        for capacidad in [1.5, 2.0, "10", None, True, False]:
            with self.subTest(capacidad=capacidad):
                with self.assertRaises(InvalidZone):
                    zona("A", capacidad)

    def test_rechaza_active_no_booleano(self):
        for active in [1, 0, "True", None]:
            with self.subTest(active=active):
                with self.assertRaises(InvalidZone):
                    zona("A", 1, active)

    def test_rechaza_id_que_no_es_uuid(self):
        for zone_id in [str(uuid4()), "abc", 5, None]:
            with self.subTest(zone_id=zone_id):
                with self.assertRaises(InvalidZone):
                    zona("A", 1, id=zone_id)

    def test_rechaza_area_que_no_es_operating_area(self):
        for area in [None, ((-15.4, 28.1), 500), {"x": -15.4, "y": 28.1, "radius_m": 500}]:
            with self.subTest(area=area):
                with self.assertRaises(InvalidZone):
                    zona("A", 1, operating_area=area)

    def test_es_inmutable(self):
        z = zona("A", 1)
        otra_area = OperatingArea(x=0, y=0, radius_m=1)
        for atributo, valor in [("name", "B"), ("capacity", 2), ("active", False), ("id", uuid4()),
                                ("operating_area", otra_area)]:
            with self.subTest(atributo=atributo):
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(z, atributo, valor)

    def test_restricciones_salen_de_la_capacidad(self):
        self.assertEqual(zona("A", 10).parking_restrictions, ParkingRestrictions(10))

    def test_jerarquia_de_excepciones(self):
        self.assertTrue(issubclass(InvalidZone, ValueError))
        self.assertTrue(issubclass(ZoneNotFound, LookupError))


class TestOperatingArea(unittest.TestCase):
    def test_creacion_valida_y_enteros_pasan_a_float(self):
        area = OperatingArea(x=-15, y=28, radius_m=500)
        self.assertEqual((area.x, area.y, area.radius_m), (-15.0, 28.0, 500.0))
        self.assertTrue(all(isinstance(v, float) for v in (area.x, area.y, area.radius_m)))
        self.assertEqual(area, OperatingArea(x=-15.0, y=28.0, radius_m=500.0))

    def test_limites_incluidos(self):
        for x, y in [(-180, -90), (180, 90), (0, 0)]:
            with self.subTest(x=x, y=y):
                OperatingArea(x=x, y=y, radius_m=1)

    def test_rechaza_coordenadas_fuera_de_rango(self):
        for x, y in [(-180.01, 0), (180.01, 0), (0, -90.01), (0, 90.01), (200, 0), (0, 100)]:
            with self.subTest(x=x, y=y):
                with self.assertRaises(InvalidZone):
                    OperatingArea(x=x, y=y, radius_m=1)

    def test_rechaza_radio_no_positivo(self):
        for radio in [0, 0.0, -1, -0.5]:
            with self.subTest(radio=radio):
                with self.assertRaises(InvalidZone):
                    OperatingArea(x=0, y=0, radius_m=radio)

    def test_rechaza_valores_que_no_son_numeros_finitos(self):
        for valor in [None, "1", True, float("nan"), float("inf"), float("-inf")]:
            for campo in ["x", "y", "radius_m"]:
                with self.subTest(campo=campo, valor=valor):
                    datos = {"x": 0, "y": 0, "radius_m": 1, campo: valor}
                    with self.assertRaises(InvalidZone):
                        OperatingArea(**datos)

    def test_es_inmutable(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            AREA.radius_m = 1


class TestParkingRestrictions(unittest.TestCase):
    def test_maximo_por_tipo_es_60_por_ciento_redondeado_hacia_arriba(self):
        casos = {0: 0, 1: 1, 2: 2, 3: 2, 4: 3, 5: 3, 6: 4, 7: 5, 10: 6, 11: 7, 15: 9, 100: 60}
        for capacidad, esperado in casos.items():
            with self.subTest(capacidad=capacidad):
                self.assertEqual(ParkingRestrictions(capacidad).max_per_vehicle_type, esperado)

    def test_ocupacion_que_cabe_no_tiene_motivos(self):
        r = ParkingRestrictions(10)
        for parked in [{}, {BIKE: 6, SCOOTER: 4}, {BIKE: 4, SCOOTER: 6}, {BIKE: 6}, {SCOOTER: 5, BIKE: 5}]:
            with self.subTest(parked=parked):
                self.assertEqual(r.violations(parked), [])

    def test_un_tipo_por_encima_del_maximo(self):
        motivos = ParkingRestrictions(10).violations({BIKE: 7, SCOOTER: 0})
        self.assertEqual(len(motivos), 1)
        self.assertIn("bike", motivos[0])

    def test_total_por_encima_de_la_capacidad(self):
        # 6 y 6 respetan el máximo por tipo, pero 12 no caben en 10 plazas.
        motivos = ParkingRestrictions(10).violations({BIKE: 6, SCOOTER: 6})
        self.assertEqual(len(motivos), 1)
        self.assertIn("12", motivos[0])

    def test_varios_motivos_a_la_vez(self):
        motivos = ParkingRestrictions(5).violations({BIKE: 4, SCOOTER: 4})
        self.assertEqual(len(motivos), 3)  # total, bike y scooter


class TestEventos(unittest.TestCase):
    def setUp(self):
        self.zona = zona("Centro", 5)

    def test_zone_data_claves_y_valores(self):
        data = zone_data(self.zona)
        self.assertEqual(set(data), {"zone_id", "name", "capacity", "active", "operating_area",
                                     "parking_restrictions"})
        self.assertIsInstance(data["zone_id"], str)
        self.assertEqual(data["zone_id"], str(self.zona.id))
        self.assertEqual(data["name"], "Centro")
        self.assertEqual(data["capacity"], 5)
        self.assertIs(data["active"], True)
        self.assertEqual(data["operating_area"], {"x": -15.4134, "y": 28.1235, "radius_m": 500.0})
        self.assertEqual(data["parking_restrictions"], {"max_per_vehicle_type": 3})

    def test_zone_data_es_serializable_en_json(self):
        data = zone_data(self.zona)
        self.assertEqual(json.loads(json.dumps(data)), data)

    def test_zone_created_y_zone_updated(self):
        casos = [(zone_created, ZONE_CREATED), (zone_updated, ZONE_UPDATED)]
        for fabrica, tipo in casos:
            with self.subTest(tipo=tipo):
                evento = fabrica(self.zona)
                self.assertIsInstance(evento, Envelope)
                self.assertEqual(evento.event_type, tipo)
                self.assertEqual(evento.source, SOURCE)
                self.assertEqual(evento.data, zone_data(self.zona))

    def test_constantes_de_eventos(self):
        self.assertEqual(SOURCE, "zones")
        self.assertEqual(ZONE_CREATED, "ZoneCreated")
        self.assertEqual(ZONE_UPDATED, "ZoneUpdated")


class TestZoneUseCases(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryZoneRepository()
        self.ocupacion = InMemoryParkingOccupancy()
        self.casos = ZoneUseCases(self.repo, self.ocupacion)

    def _zona_guardada(self, nombre="Centro", capacidad=10):
        """Crea una zona con el caso de uso y limpia el registro de save."""
        z = self.casos.create_zone(nombre, capacidad, AREA)
        self.repo.save_calls.clear()
        return z

    def test_los_adaptadores_en_memoria_cumplen_los_puertos(self):
        self.assertIsInstance(self.repo, ZoneRepository)
        self.assertIsInstance(self.ocupacion, ParkingOccupancy)

    # create_zone
    def test_crear_zona_devuelve_zona_activa(self):
        z = self.casos.create_zone("Centro", 10, AREA)
        self.assertEqual(z.name, "Centro")
        self.assertEqual(z.capacity, 10)
        self.assertEqual(z.operating_area, AREA)
        self.assertTrue(z.active)
        self.assertEqual(self.repo.get(z.id).zone, z)

    def test_crear_zona_guarda_una_vez_con_evento_zone_created(self):
        z = self.casos.create_zone("Centro", 10, AREA)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, z)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0].event_type, ZONE_CREATED)
        self.assertEqual(eventos[0].data, zone_data(z))

    def test_crear_zona_invalida_lanza_error_y_no_guarda(self):
        for nombre, capacidad, area in [("", 1, AREA), ("  ", 1, AREA), ("A", -1, AREA),
                                        ("A", 1.5, AREA), ("A", True, AREA), ("A", 1, None)]:
            with self.subTest(nombre=nombre, capacidad=capacidad, area=area):
                with self.assertRaises(InvalidZone):
                    self.casos.create_zone(nombre, capacidad, area)
                self.assertEqual(self.repo.save_calls, [])

    def test_crear_no_consulta_la_ocupacion(self):
        self.casos.create_zone("Centro", 10, AREA)
        self.assertEqual(self.ocupacion.queries, [])

    # update_zone
    def test_actualizar_solo_nombre(self):
        z = self._zona_guardada()
        nueva = self.casos.update_zone(z.id, name="Norte")
        self.assertEqual(nueva.name, "Norte")
        self.assertEqual(nueva.capacity, z.capacity)
        self.assertEqual(nueva.id, z.id)
        self.assertEqual(nueva.operating_area, z.operating_area)
        self.assertTrue(nueva.active)

    def test_actualizar_solo_capacidad(self):
        z = self._zona_guardada()
        nueva = self.casos.update_zone(z.id, capacity=3)
        self.assertEqual(nueva.name, z.name)
        self.assertEqual(nueva.capacity, 3)
        self.assertEqual(nueva.id, z.id)
        self.assertTrue(nueva.active)

    def test_actualizar_nombre_y_capacidad(self):
        z = self._zona_guardada()
        nueva = self.casos.update_zone(z.id, name="Sur", capacity=0)
        self.assertEqual((nueva.name, nueva.capacity), ("Sur", 0))
        self.assertEqual(nueva.id, z.id)
        self.assertTrue(nueva.active)

    def test_actualizar_guarda_con_un_evento_zone_updated(self):
        z = self._zona_guardada()
        nueva = self.casos.update_zone(z.id, name="Norte", capacity=4)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, nueva)
        self.assertEqual(self.repo.get(z.id).zone, nueva)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0].event_type, ZONE_UPDATED)
        self.assertEqual(eventos[0].data, zone_data(nueva))
        self.assertEqual(eventos[0].data["name"], "Norte")
        self.assertEqual(eventos[0].data["capacity"], 4)
        self.assertEqual(eventos[0].data["parking_restrictions"], {"max_per_vehicle_type": 3})

    def test_actualizar_sin_cambios_no_guarda(self):
        z = self._zona_guardada()
        casos = [{}, {"name": z.name}, {"capacity": z.capacity},
                 {"name": z.name, "capacity": z.capacity}]
        for kwargs in casos:
            with self.subTest(kwargs=kwargs):
                resultado = self.casos.update_zone(z.id, **kwargs)
                self.assertEqual(resultado, z)
                self.assertEqual(self.repo.save_calls, [])

    def test_actualizar_con_capacidad_negativa_falla_y_no_guarda(self):
        z = self._zona_guardada()
        with self.assertRaises(InvalidZone):
            self.casos.update_zone(z.id, capacity=-1)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone, z)

    def test_el_area_no_se_puede_actualizar(self):
        z = self._zona_guardada()
        with self.assertRaises(TypeError):
            self.casos.update_zone(z.id, operating_area=OperatingArea(x=0, y=0, radius_m=1))
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone.operating_area, AREA)

    def test_actualizar_zona_inactiva_lanza_zone_inactive(self):
        z = self._zona_guardada()
        self.casos.deactivate_zone(z.id)
        self.repo.save_calls.clear()
        with self.assertRaises(ZoneInactive):
            self.casos.update_zone(z.id, name="Otro")
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone.name, z.name)

    def test_actualizar_zona_inexistente(self):
        with self.assertRaises(ZoneNotFound):
            self.casos.update_zone(uuid4(), name="X")
        self.assertEqual(self.repo.save_calls, [])

    # update_zone: capacidad frente a lo aparcado
    def test_bajar_capacidad_si_lo_aparcado_cabe(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 3, SCOOTER: 2}
        nueva = self.casos.update_zone(z.id, capacity=5)  # máximo por tipo 3
        self.assertEqual(nueva.capacity, 5)
        self.assertEqual(self.ocupacion.queries, [z.id])
        self.assertEqual(len(self.repo.save_calls), 1)

    def test_bajar_capacidad_por_debajo_del_total_aparcado_falla(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 4, SCOOTER: 4}
        with self.assertRaises(CapacityBelowOccupancy):
            self.casos.update_zone(z.id, capacity=7)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(z.id).zone, z)

    def test_bajar_capacidad_dejando_un_tipo_sobre_el_maximo_falla(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 4}
        with self.assertRaises(CapacityBelowOccupancy):
            self.casos.update_zone(z.id, capacity=5)  # caben 5, pero el máximo por tipo es 3
        self.assertEqual(self.repo.save_calls, [])

    def test_bajar_capacidad_sin_poder_consultar_la_ocupacion_falla(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.unavailable = True
        with self.assertRaises(OccupancyUnavailable):
            self.casos.update_zone(z.id, capacity=5)
        self.assertEqual(self.repo.save_calls, [])

    def test_si_la_capacidad_no_baja_no_se_consulta_la_ocupacion(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.unavailable = True  # si se consultara, fallaría
        self.casos.update_zone(z.id, capacity=12)
        self.casos.update_zone(z.id, name="Norte")
        self.assertEqual(self.ocupacion.queries, [])
        self.assertEqual(len(self.repo.save_calls), 2)

    def test_ocupacion_que_falla_con_cambio_de_nombre_no_guarda_nada(self):
        z = self._zona_guardada(capacidad=10)
        self.ocupacion.parked[z.id] = {BIKE: 6, SCOOTER: 4}
        with self.assertRaises(CapacityBelowOccupancy):
            self.casos.update_zone(z.id, name="Norte", capacity=9)
        self.assertEqual(self.repo.get(z.id).zone.name, "Centro")

    # deactivate_zone
    def test_desactivar_guarda_zone_updated_con_active_false(self):
        z = self._zona_guardada()
        resultado = self.casos.deactivate_zone(z.id)
        self.assertFalse(resultado.active)
        self.assertEqual(resultado.id, z.id)
        self.assertEqual(resultado.name, z.name)
        self.assertEqual(resultado.capacity, z.capacity)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, resultado)
        self.assertEqual([e.event_type for e in eventos], [ZONE_UPDATED])
        self.assertIs(eventos[0].data["active"], False)
        self.assertEqual(eventos[0].data, zone_data(resultado))

    def test_desactivar_dos_veces_es_idempotente(self):
        z = self._zona_guardada()
        primera = self.casos.deactivate_zone(z.id)
        self.repo.save_calls.clear()
        segunda = self.casos.deactivate_zone(z.id)
        self.assertEqual(segunda, primera)
        self.assertFalse(segunda.active)
        self.assertEqual(self.repo.save_calls, [])

    def test_desactivar_zona_inexistente(self):
        with self.assertRaises(ZoneNotFound):
            self.casos.deactivate_zone(uuid4())
        self.assertEqual(self.repo.save_calls, [])

    # Dos peticiones a la vez: la segunda llega cuando la primera ya ha cargado la zona.
    def _al_consultar_ocupacion(self, accion):
        def parked_by_type(zone_id):
            accion()
            return {}
        self.ocupacion.parked_by_type = parked_by_type

    def test_un_cambio_no_reactiva_la_zona_dada_de_baja_a_la_vez(self):
        z = self._zona_guardada(capacidad=10)
        self._al_consultar_ocupacion(lambda: self.casos.deactivate_zone(z.id))
        with self.assertRaises(ConcurrentUpdate):
            self.casos.update_zone(z.id, capacity=5)
        final = self.repo.get(z.id).zone
        self.assertEqual((final.active, final.capacity), (False, 10))
        self.assertEqual(len(self.repo.save_calls), 1)  # solo la baja

    def test_un_cambio_no_pisa_otro_cambio_a_la_vez(self):
        z = self._zona_guardada(capacidad=10)
        self._al_consultar_ocupacion(lambda: self.casos.update_zone(z.id, name="Norte"))
        with self.assertRaises(ConcurrentUpdate):
            self.casos.update_zone(z.id, capacity=5)
        final = self.repo.get(z.id).zone
        self.assertEqual((final.name, final.capacity), ("Norte", 10))
        self.assertEqual(len(self.repo.save_calls), 1)

    def test_una_baja_no_pisa_un_cambio_a_la_vez_y_se_puede_repetir(self):
        z = self._zona_guardada()
        antigua = self.repo.get(z.id)
        self.casos.update_zone(z.id, name="Norte")
        with patch.object(self.repo, "get", return_value=antigua):
            with self.assertRaises(ConcurrentUpdate):
                self.casos.deactivate_zone(z.id)
        self.assertTrue(self.repo.get(z.id).zone.active)
        final = self.casos.deactivate_zone(z.id)
        self.assertEqual((final.name, final.active), ("Norte", False))

    def test_la_version_empieza_en_1_y_sube_al_guardar(self):
        z = self._zona_guardada()
        self.assertEqual(self.repo.get(z.id).version, 1)
        self.casos.update_zone(z.id, name="Norte")
        self.assertEqual(self.repo.get(z.id).version, 2)


if __name__ == "__main__":
    unittest.main()
