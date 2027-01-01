import uuid
from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

from services.reservations.adapters.table_repository import TableReservationRepository
from services.reservations.api import create_app
from services.reservations.domain.errors import VehicleNotFound
from services.reservations.domain.model import VehicleInfo
from services.reservations.domain.service import ReservationService
from services.reservations.main import EXPIRATION_ISSUER
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.ports import Actor
from urbanmove_shared.service_token import ServiceTokenSigner, ServiceTokenVerifier

CLAVE_JWT = "j" * 32
CLAVE_L1 = "e" * 32
TTL = timedelta(seconds=60)
ZONA = str(uuid.UUID(int=1))
BICI = str(uuid.UUID(int=10))
PATIN = str(uuid.UUID(int=11))


class FakeCatalog:
    """Disponibilidad de mentira: los vehículos se dan de alta en `vehiculos`; `error` hace que falle."""

    def __init__(self):
        self.vehiculos, self.error, self.llamadas = {}, None, 0

    def poner(self, vehicle_id, state="AVAILABLE", zone_id=ZONA, vehicle_type="bike"):
        self.vehiculos[vehicle_id] = VehicleInfo(vehicle_id, vehicle_type, state, zone_id)

    def get(self, vehicle_id):
        self.llamadas += 1
        if self.error:
            raise self.error
        if vehicle_id not in self.vehiculos:
            raise VehicleNotFound("el vehículo no existe")
        return self.vehiculos[vehicle_id]


def actor(user_ref="ana", role="user", clock=None):
    return Actor(user_ref=user_ref, role=role, auth_time=(clock or FixedClock()).now())


@pytest.fixture
def ctx():
    """Reservas completo en memoria, con la hora controlada. BICI y PATIN están disponibles en ZONA."""
    clock, bus = FixedClock(), InMemoryBus()
    table = InMemoryTransactionalTable(publisher=bus)  # publica el outbox al confirmar, como Streams + relay
    repo = TableReservationRepository(table)
    catalog = FakeCatalog()
    catalog.poner(BICI)
    catalog.poner(PATIN, vehicle_type="scooter")
    return SimpleNamespace(clock=clock, bus=bus, table=table, repo=repo, catalog=catalog,
                           service=ReservationService(repo, catalog, bus, clock, TTL),
                           eventos=lambda: [(topic, e.event_type, e.data) for topic, e in bus.published])


@pytest.fixture
def client(ctx):
    return TestClient(create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock),
                                 ServiceTokenVerifier(CLAVE_L1, EXPIRATION_ISSUER, ctx.clock)))


@pytest.fixture
def auth(ctx):
    """Cabecera con un token como los de Identidad; los argumentos permiten estropearlo."""
    def crear(user_ref="ana", role="user", key=CLAVE_JWT, **cambios):
        claims = {"sub": user_ref, "role": role, "type": "access", "iss": "urbanmove-identity",
                  "auth_time": int(ctx.clock.now().timestamp()),
                  "exp": ctx.clock.now() + timedelta(minutes=15)} | cambios
        return {"Authorization": f"Bearer {jwt.encode(claims, key, algorithm='HS256')}"}
    return crear


@pytest.fixture
def l1(ctx):
    """Cabecera con el token de servicio de L1."""
    def crear(key=CLAVE_L1, issuer=EXPIRATION_ISSUER):
        return {"X-Service-Token": ServiceTokenSigner(key, issuer, ctx.clock).sign()}
    return crear
