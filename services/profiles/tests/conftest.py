from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

from services.profiles.adapters.table_repository import TableProfileRepository
from services.profiles.api import create_app
from services.profiles.domain.service import ProfileService
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus

CLAVE_JWT = "j" * 32


class FakeLoginEmail:
    """Identidad de mentira: anota las llamadas, devuelve ids `cambio-<n>` y falla si se le pide."""

    def __init__(self):
        self.calls, self.error = [], None

    def reserve(self, actor, email, current_password, profile_version):
        change_id = f"cambio-{len(self.calls)}"
        self.calls.append((change_id, email, current_password, profile_version))
        if self.error:
            raise self.error
        return change_id


@pytest.fixture
def ctx():
    """Perfiles completo en memoria, con la hora controlada."""
    clock, bus = FixedClock(), InMemoryBus()
    table = InMemoryTransactionalTable(publisher=bus)  # publica el outbox al confirmar, como Streams + relay
    profiles = TableProfileRepository(table)
    login_email = FakeLoginEmail()
    return SimpleNamespace(clock=clock, bus=bus, profiles=profiles, login_email=login_email,
                           service=ProfileService(profiles, login_email, clock))


@pytest.fixture
def client(ctx):
    return TestClient(create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock)))


@pytest.fixture
def auth(ctx):
    """Cabecera con un token como los de Identidad; los argumentos permiten estropearlo."""
    def crear(user_ref="ana", role="user", key=CLAVE_JWT, **cambios):
        claims = {"sub": user_ref, "role": role, "type": "access", "iss": "urbanmove-identity",
                  "auth_time": int(ctx.clock.now().timestamp()),
                  "exp": ctx.clock.now() + timedelta(minutes=15)} | cambios
        return {"Authorization": f"Bearer {jwt.encode(claims, key, algorithm='HS256')}"}
    return crear
