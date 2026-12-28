"""Tests de la API de Disponibilidad con los adaptadores en memoria. Comando en test_state_machine.py."""

import asyncio
import unittest
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus

from adapters.memory import InMemoryAvailabilityRepository
from api import create_app
from domain.events import VehicleEvent
from domain.occupancy import ZoneLimits
from domain.state_machine import VehicleEventType
from domain.vehicle import VehicleType
from use_cases import AvailabilityUseCases

BIKE, SCOOTER = VehicleType.BIKE, VehicleType.SCOOTER
CENTRO = uuid4()


class ApiTestCase(unittest.TestCase):
    """Zona de capacidad 5 (máximo 3 por tipo) con 3 bicis, una de ellas reservada, y 1 patinete."""

    def setUp(self):
        self.repo = InMemoryAvailabilityRepository()
        self.bus = InMemoryBus()
        self.casos = AvailabilityUseCases(self.repo, self.bus)
        self.client = TestClient(create_app(self.repo, self.bus))
        self.casos.apply_zone_event(ZoneLimits(CENTRO, 5, 3), "2026-12-25T10:00:00Z")
        self.bici, *_ = [self.alta(tipo) for tipo in (BIKE, BIKE, BIKE, SCOOTER)]
        self.aplicar("VehicleReserved", self.bici)

    def aplicar(self, evento, vehiculo, **datos):
        self.casos.apply_vehicle_event(VehicleEvent(str(uuid4()), VehicleEventType(evento), str(uuid4()), vehiculo, **datos))

    def alta(self, tipo):
        vehiculo = uuid4()
        self.aplicar("VehicleRegistered", vehiculo, vehicle_type=tipo, zone_id=CENTRO)
        return vehiculo


class TestApi(ApiTestCase):
    def test_health(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

    def test_buscar_vehiculo_responde_y_cuenta_como_demanda(self):
        r = self.client.get(f"/availability/zones/{CENTRO}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"zone_id": str(CENTRO), "available": {"bike": 2, "scooter": 1}})
        self.assertEqual([e.event_type for _, e in self.bus.published], ["AvailabilitySearched"])

    def test_la_busqueda_se_publica_despues_de_responder(self):
        """Se llama a la app directamente (ASGI) porque TestClient no deja ver el orden."""
        orden = []

        class PublicadorEspia:
            def publish(self, topic, envelope):
                orden.append(envelope.event_type)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(mensaje):
            if mensaje["type"] == "http.response.body" and not mensaje.get("more_body", False):
                orden.append("respuesta enviada")

        ruta = f"/availability/zones/{CENTRO}"
        scope = {"type": "http", "method": "GET", "path": ruta, "query_string": b"", "headers": []}
        asyncio.run(create_app(self.repo, PublicadorEspia())(scope, receive, send))
        self.assertEqual(orden, ["respuesta enviada", "AvailabilitySearched"])

    def test_si_falla_la_publicacion_el_usuario_recibe_su_respuesta(self):
        class PublicadorRoto:
            def publish(self, topic, envelope):
                raise ConnectionError("SNS no responde")

        client = TestClient(create_app(self.repo, PublicadorRoto()))
        with self.assertLogs("use_cases", "WARNING"):
            r = client.get(f"/availability/zones/{CENTRO}")
        self.assertEqual((r.status_code, r.json()["available"]), (200, {"bike": 2, "scooter": 1}))

    def test_parking_responde_y_no_cuenta_como_demanda(self):
        r = self.client.get(f"/availability/zones/{CENTRO}/parking")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            r.json(),
            {
                "zone_id": str(CENTRO),
                "capacity": 5,
                "max_per_vehicle_type": 3,
                "parked": {"bike": 3, "scooter": 1},
                "full": {"bike": True, "scooter": False},
            },
        )
        self.assertEqual(self.bus.published, [])

    def test_vehiculo(self):
        r = self.client.get(f"/availability/vehicles/{self.bici}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            r.json(),
            {"id": str(self.bici), "vehicle_type": "bike", "state": "RESERVED", "zone_id": str(CENTRO)},
        )

    def test_vehiculo_en_viaje_no_tiene_zona(self):
        self.aplicar("RideStarted", self.bici)
        datos = self.client.get(f"/availability/vehicles/{self.bici}").json()
        self.assertEqual((datos["state"], datos["zone_id"]), ("IN_USE", None))

    def test_id_desconocido_da_404_y_mal_formado_422(self):
        for ruta in ("/availability/zones/{}", "/availability/zones/{}/parking", "/availability/vehicles/{}"):
            with self.subTest(ruta=ruta):
                self.assertEqual(self.client.get(ruta.format(uuid4())).status_code, 404)
                self.assertEqual(self.client.get(ruta.format("no-es-uuid")).status_code, 422)
        self.assertEqual(self.bus.published, [])

    def test_no_se_puede_cambiar_nada_por_http(self):
        for metodo in ("post", "put", "patch", "delete"):
            with self.subTest(metodo=metodo):
                r = getattr(self.client, metodo)(f"/availability/vehicles/{self.bici}")
                self.assertEqual(r.status_code, 405)


class TestCorrelationId(ApiTestCase):
    def buscar(self, cabecera):
        r = self.client.get(f"/availability/zones/{CENTRO}", headers={"X-Correlation-Id": cabecera})
        return r.headers["X-Correlation-Id"], self.bus.published[-1][1].correlation_id

    def test_se_devuelve_y_lo_hereda_el_evento(self):
        enviado = str(uuid4())
        self.assertEqual(self.buscar(enviado), (enviado, enviado))

    def test_si_no_es_un_uuid_se_genera_otro(self):
        devuelto, del_evento = self.buscar("no-es-uuid")
        self.assertEqual(str(UUID(devuelto)), devuelto)
        self.assertEqual(devuelto, del_evento)


if __name__ == "__main__":
    unittest.main()
