r"""Tests del servicio de Zonas: dominio, eventos y casos de uso.

Este fichero solo usa la biblioteca estándar (unittest), pero la carpeta de tests incluye
test_api.py, que necesita FastAPI: se ejecuta con el intérprete del venv. En PowerShell, desde `urbanmove/`:

    $env:PYTHONPATH = "services\zones;shared"; $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe -m unittest discover -s services\zones\tests -v
"""
import dataclasses
import json
import unittest
from uuid import UUID, uuid4

from urbanmove_shared.envelope import Envelope

from domain.events import (
    SOURCE,
    ZONE_CREATED,
    ZONE_UPDATED,
    zone_created,
    zone_data,
    zone_updated,
)
from domain.zone import InvalidZone, Zone, ZoneInactive, ZoneNotFound
from ports import ZoneRepository
from use_cases import ZoneUseCases


class FakeZoneRepository:
    """Repositorio falso: dict de zonas y registro de cada llamada a save."""

    def __init__(self) -> None:
        self.zones: dict[UUID, Zone] = {}
        self.save_calls: list[tuple[Zone, list[Envelope]]] = []

    def get(self, zone_id):
        return self.zones.get(zone_id)

    def list_all(self):
        return list(self.zones.values())

    def save(self, zone, events):
        self.save_calls.append((zone, list(events)))
        self.zones[zone.id] = zone


class TestZone(unittest.TestCase):
    def test_creacion_valida(self):
        zona = Zone(name="Centro", capacity=10, active=True)
        self.assertEqual(zona.name, "Centro")
        self.assertEqual(zona.capacity, 10)
        self.assertTrue(zona.active)

    def test_id_uuid_por_defecto_y_distinto_entre_zonas(self):
        a = Zone(name="A", capacity=1, active=True)
        b = Zone(name="B", capacity=1, active=True)
        self.assertIsInstance(a.id, UUID)
        self.assertIsInstance(b.id, UUID)
        self.assertNotEqual(a.id, b.id)

    def test_capacidad_cero_es_valida(self):
        self.assertEqual(Zone(name="A", capacity=0, active=True).capacity, 0)

    def test_rechaza_nombre_invalido(self):
        for nombre in ["", "   ", "\t\n", None, 123, b"abc"]:
            with self.subTest(nombre=nombre):
                with self.assertRaises(InvalidZone):
                    Zone(name=nombre, capacity=1, active=True)

    def test_rechaza_capacidad_negativa(self):
        for capacidad in [-1, -100]:
            with self.subTest(capacidad=capacidad):
                with self.assertRaises(InvalidZone):
                    Zone(name="A", capacity=capacidad, active=True)

    def test_rechaza_capacidad_no_entera(self):
        for capacidad in [1.5, 2.0, "10", None, True, False]:
            with self.subTest(capacidad=capacidad):
                with self.assertRaises(InvalidZone):
                    Zone(name="A", capacity=capacidad, active=True)

    def test_rechaza_active_no_booleano(self):
        for active in [1, 0, "True", None]:
            with self.subTest(active=active):
                with self.assertRaises(InvalidZone):
                    Zone(name="A", capacity=1, active=active)

    def test_rechaza_id_que_no_es_uuid(self):
        for zone_id in [str(uuid4()), "abc", 5, None]:
            with self.subTest(zone_id=zone_id):
                with self.assertRaises(InvalidZone):
                    Zone(name="A", capacity=1, active=True, id=zone_id)

    def test_es_inmutable(self):
        zona = Zone(name="A", capacity=1, active=True)
        for atributo, valor in [("name", "B"), ("capacity", 2), ("active", False), ("id", uuid4())]:
            with self.subTest(atributo=atributo):
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(zona, atributo, valor)

    def test_jerarquia_de_excepciones(self):
        self.assertTrue(issubclass(InvalidZone, ValueError))
        self.assertTrue(issubclass(ZoneNotFound, LookupError))


class TestEventos(unittest.TestCase):
    def setUp(self):
        self.zona = Zone(name="Centro", capacity=5, active=True)

    def test_zone_data_claves_y_valores(self):
        data = zone_data(self.zona)
        self.assertEqual(set(data), {"zone_id", "name", "capacity", "active"})
        self.assertIsInstance(data["zone_id"], str)
        self.assertEqual(data["zone_id"], str(self.zona.id))
        self.assertEqual(data["name"], "Centro")
        self.assertEqual(data["capacity"], 5)
        self.assertIs(data["active"], True)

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
        self.repo = FakeZoneRepository()
        self.casos = ZoneUseCases(self.repo)

    def _zona_guardada(self, nombre="Centro", capacidad=10):
        """Crea una zona con el caso de uso y limpia el registro de save."""
        zona = self.casos.create_zone(nombre, capacidad)
        self.repo.save_calls.clear()
        return zona

    def test_el_fake_cumple_el_puerto(self):
        self.assertIsInstance(self.repo, ZoneRepository)

    # create_zone
    def test_crear_zona_devuelve_zona_activa(self):
        zona = self.casos.create_zone("Centro", 10)
        self.assertEqual(zona.name, "Centro")
        self.assertEqual(zona.capacity, 10)
        self.assertTrue(zona.active)
        self.assertEqual(self.repo.get(zona.id), zona)

    def test_crear_zona_guarda_una_vez_con_evento_zone_created(self):
        zona = self.casos.create_zone("Centro", 10)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, zona)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0].event_type, ZONE_CREATED)
        self.assertEqual(eventos[0].data, zone_data(zona))

    def test_crear_zona_invalida_lanza_error_y_no_guarda(self):
        for nombre, capacidad in [("", 1), ("  ", 1), ("A", -1), ("A", 1.5), ("A", True)]:
            with self.subTest(nombre=nombre, capacidad=capacidad):
                with self.assertRaises(InvalidZone):
                    self.casos.create_zone(nombre, capacidad)
                self.assertEqual(self.repo.save_calls, [])

    # update_zone
    def test_actualizar_solo_nombre(self):
        zona = self._zona_guardada()
        nueva = self.casos.update_zone(zona.id, name="Norte")
        self.assertEqual(nueva.name, "Norte")
        self.assertEqual(nueva.capacity, zona.capacity)
        self.assertEqual(nueva.id, zona.id)
        self.assertTrue(nueva.active)

    def test_actualizar_solo_capacidad(self):
        zona = self._zona_guardada()
        nueva = self.casos.update_zone(zona.id, capacity=3)
        self.assertEqual(nueva.name, zona.name)
        self.assertEqual(nueva.capacity, 3)
        self.assertEqual(nueva.id, zona.id)
        self.assertTrue(nueva.active)

    def test_actualizar_nombre_y_capacidad(self):
        zona = self._zona_guardada()
        nueva = self.casos.update_zone(zona.id, name="Sur", capacity=0)
        self.assertEqual((nueva.name, nueva.capacity), ("Sur", 0))
        self.assertEqual(nueva.id, zona.id)
        self.assertTrue(nueva.active)

    def test_actualizar_guarda_con_un_evento_zone_updated(self):
        zona = self._zona_guardada()
        nueva = self.casos.update_zone(zona.id, name="Norte", capacity=4)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, nueva)
        self.assertEqual(self.repo.get(zona.id), nueva)
        self.assertEqual(len(eventos), 1)
        self.assertEqual(eventos[0].event_type, ZONE_UPDATED)
        self.assertEqual(eventos[0].data, zone_data(nueva))
        self.assertEqual(eventos[0].data["name"], "Norte")
        self.assertEqual(eventos[0].data["capacity"], 4)

    def test_actualizar_sin_cambios_no_guarda(self):
        zona = self._zona_guardada()
        casos = [{}, {"name": zona.name}, {"capacity": zona.capacity},
                 {"name": zona.name, "capacity": zona.capacity}]
        for kwargs in casos:
            with self.subTest(kwargs=kwargs):
                resultado = self.casos.update_zone(zona.id, **kwargs)
                self.assertEqual(resultado, zona)
                self.assertEqual(self.repo.save_calls, [])

    def test_actualizar_con_capacidad_negativa_falla_y_no_guarda(self):
        zona = self._zona_guardada()
        with self.assertRaises(InvalidZone):
            self.casos.update_zone(zona.id, capacity=-1)
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(zona.id), zona)

    def test_actualizar_zona_inactiva_lanza_zone_inactive(self):
        zona = self._zona_guardada()
        self.casos.deactivate_zone(zona.id)
        self.repo.save_calls.clear()
        with self.assertRaises(ZoneInactive):
            self.casos.update_zone(zona.id, name="Otro")
        self.assertEqual(self.repo.save_calls, [])
        self.assertEqual(self.repo.get(zona.id).name, zona.name)

    def test_actualizar_zona_inexistente(self):
        with self.assertRaises(ZoneNotFound):
            self.casos.update_zone(uuid4(), name="X")
        self.assertEqual(self.repo.save_calls, [])

    # deactivate_zone
    def test_desactivar_guarda_zone_updated_con_active_false(self):
        zona = self._zona_guardada()
        resultado = self.casos.deactivate_zone(zona.id)
        self.assertFalse(resultado.active)
        self.assertEqual(resultado.id, zona.id)
        self.assertEqual(resultado.name, zona.name)
        self.assertEqual(resultado.capacity, zona.capacity)
        self.assertEqual(len(self.repo.save_calls), 1)
        guardada, eventos = self.repo.save_calls[0]
        self.assertEqual(guardada, resultado)
        self.assertEqual([e.event_type for e in eventos], [ZONE_UPDATED])
        self.assertIs(eventos[0].data["active"], False)
        self.assertEqual(eventos[0].data, zone_data(resultado))

    def test_desactivar_dos_veces_es_idempotente(self):
        zona = self._zona_guardada()
        primera = self.casos.deactivate_zone(zona.id)
        self.repo.save_calls.clear()
        segunda = self.casos.deactivate_zone(zona.id)
        self.assertEqual(segunda, primera)
        self.assertFalse(segunda.active)
        self.assertEqual(self.repo.save_calls, [])

    def test_desactivar_zona_inexistente(self):
        with self.assertRaises(ZoneNotFound):
            self.casos.deactivate_zone(uuid4())
        self.assertEqual(self.repo.save_calls, [])


if __name__ == "__main__":
    unittest.main()
