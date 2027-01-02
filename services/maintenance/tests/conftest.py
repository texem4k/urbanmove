from datetime import timedelta
from threading import Lock
from types import SimpleNamespace

import boto3
import jwt
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from services.maintenance.adapters.aws.dynamodb_repository import DynamoMaintenanceRepository
from services.maintenance.adapters.memory.memory_repository import InMemoryMaintenanceRepository
from services.maintenance.adapters.memory.memory_vehicles import InMemoryVehicleState
from services.maintenance.api import create_app
from services.maintenance.domain.service import MaintenanceService
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.service_token import ISSUER_MAINTENANCE_DETECTOR, ServiceTokenSigner, ServiceTokenVerifier

CLAVE_JWT = "j" * 32
CLAVE_L2 = "d" * 32
TABLA = "um-maintenance"


def crear_tabla(client):
    """La tabla que debe crear Terraform (ver README)."""
    def clave(hash_key, range_key):
        return [{"AttributeName": hash_key, "KeyType": "HASH"}, {"AttributeName": range_key, "KeyType": "RANGE"}]

    def indice(nombre, hash_key):
        return {"IndexName": nombre, "KeySchema": clave(hash_key, "list_key"), "Projection": {"ProjectionType": "ALL"}}

    client.create_table(
        TableName=TABLA, BillingMode="PAY_PER_REQUEST", KeySchema=clave("PK", "SK"),
        AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                              for a in ("PK", "SK", "entity", "vehicle_id", "list_key")],
        GlobalSecondaryIndexes=[indice("orders-by-date", "entity"), indice("orders-by-vehicle", "vehicle_id")])


def de_una_en_una(client):
    """`moto` no aísla las transacciones entre hilos, y DynamoDB sí: sin esto, los tests simultáneos fallan a veces."""
    candado, llamar = Lock(), client._make_api_call

    def con_candado(*args, **kwargs):
        with candado:
            return llamar(*args, **kwargs)
    client._make_api_call = con_candado


@pytest.fixture
def dynamodb(monkeypatch):
    for variable in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(variable, "test")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        crear_tabla(client)
        de_una_en_una(client)
        yield client


@pytest.fixture(params=["memory", "dynamodb"])
def ctx(request):
    """Mantenimiento completo, con la hora controlada. Los dos backends deben comportarse igual."""
    clock = FixedClock()
    if request.param == "memory":
        bus = InMemoryBus()
        repository = InMemoryMaintenanceRepository(InMemoryTransactionalTable(publisher=bus))

        def events():
            return [evento for _, evento in bus.published]
    else:
        client = request.getfixturevalue("dynamodb")
        repository = DynamoMaintenanceRepository(client, TABLA)

        def events():
            items = client.scan(TableName=TABLA)["Items"]
            eventos = [Envelope.from_json(i["envelope"]["S"]) for i in items if i["PK"]["S"].startswith("OUTBOX#")]
            return sorted(eventos, key=lambda e: e.timestamp)  # `scan` no los devuelve en orden
    vehicles = InMemoryVehicleState()
    return SimpleNamespace(clock=clock, repository=repository, events=events, vehicles=vehicles,
                           service=MaintenanceService(repository, vehicles, clock))


@pytest.fixture
def client(ctx):
    return TestClient(create_app(ctx.service, JwtTokenVerifier(CLAVE_JWT, ctx.clock),
                                 ServiceTokenVerifier(CLAVE_L2, ISSUER_MAINTENANCE_DETECTOR, ctx.clock)))


@pytest.fixture
def auth(ctx):
    """Cabecera con un token como los de Identidad; los argumentos permiten estropearlo."""
    def crear(role="maintenance", key=CLAVE_JWT, **cambios):
        claims = {"sub": "leo", "role": role, "type": "access", "iss": "urbanmove-identity",
                  "auth_time": int(ctx.clock.now().timestamp()),
                  "exp": ctx.clock.now() + timedelta(minutes=15)} | cambios
        return {"Authorization": f"Bearer {jwt.encode(claims, key, algorithm='HS256')}"}
    return crear


@pytest.fixture
def auth_l2(ctx):
    """Cabecera con el token de servicio de L2; los argumentos permiten estropearlo."""
    def crear(key=CLAVE_L2, issuer=ISSUER_MAINTENANCE_DETECTOR):
        return {"X-Service-Token": ServiceTokenSigner(key, issuer, ctx.clock).sign()}
    return crear
