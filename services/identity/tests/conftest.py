from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.adapters.memory_repository import InMemoryAccountRepository
from services.identity.api import create_app
from services.identity.domain import passwords
from services.identity.domain.service import IdentityService
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus

CLAVE_JWT = "j" * 32


@pytest.fixture(autouse=True)
def _scrypt_barato(monkeypatch):
    """scrypt es lento a propósito: aquí se abarata para que los tests tarden segundos, no medio minuto."""
    monkeypatch.setattr(passwords, "_N", 2**4)
    monkeypatch.setattr(passwords, "_P", 1)


@pytest.fixture
def ctx():
    """Identidad completa en memoria, con la hora controlada."""
    clock, bus = FixedClock(), InMemoryBus()
    accounts = InMemoryAccountRepository(bus)
    tokens = JwtTokenService(CLAVE_JWT, clock, timedelta(minutes=15), timedelta(days=7))
    service = IdentityService(accounts, tokens, clock, pseudonym_key="p" * 32)
    return SimpleNamespace(clock=clock, bus=bus, accounts=accounts, service=service, jwt_key=CLAVE_JWT)


@pytest.fixture
def client(ctx):
    return TestClient(create_app(ctx.service))
