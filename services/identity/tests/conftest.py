from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.adapters.table_repository import TableAccountRepository
from services.identity.api import create_app
from services.identity.domain import passwords
from services.identity.domain.service import IdentityService
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus

CLAVE_JWT = "j" * 32
CLAVE_SERVICIO = "s" * 32


@pytest.fixture(autouse=True)
def _argon2_barato(monkeypatch):
    """Argon2id es costoso a propósito: aquí se abarata para que los tests sean rápidos."""
    monkeypatch.setattr(passwords, "_MEMORIA_KIB", 8)
    monkeypatch.setattr(passwords, "_ITERACIONES", 1)


@pytest.fixture
def ctx():
    """Identidad completa en memoria, con la hora controlada."""
    clock, bus = FixedClock(), InMemoryBus()
    table = InMemoryTransactionalTable(publisher=bus)  # publica el outbox al confirmar, como Streams + relay
    accounts = TableAccountRepository(table)
    tokens = JwtTokenService(CLAVE_JWT, clock, timedelta(minutes=15), timedelta(days=7), CLAVE_SERVICIO)
    service = IdentityService(accounts, tokens, clock, pseudonym_key="p" * 32)
    return SimpleNamespace(clock=clock, bus=bus, table=table, accounts=accounts, tokens=tokens, service=service,
                           jwt_key=CLAVE_JWT)


@pytest.fixture
def client(ctx):
    return TestClient(create_app(ctx.service, ctx.tokens))


@pytest.fixture
def service_token(ctx):
    """Como el que firma Perfiles; los argumentos permiten estropearlo."""
    def crear(key=CLAVE_SERVICIO, **cambios):
        ahora = ctx.clock.now()
        claims = {"iss": "urbanmove-profiles", "type": "service", "iat": ahora, "exp": ahora + timedelta(seconds=60)}
        return jwt.encode(claims | cambios, key, algorithm="HS256")
    return crear
