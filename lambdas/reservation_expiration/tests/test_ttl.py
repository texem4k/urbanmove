"""Test del TTL (plan §13, tarea de A): L1 contra el Reservas real, en memoria y con la hora controlada.

Si el contrato entre los dos cambia (ruta, cabecera, emisor, respuesta), falla aquí.
"""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import handler
from handler import ExpirationFailed, expire_due
from services.reservations.adapters.table_repository import TableReservationRepository
from services.reservations.api import PLAZO_EXPIRACION, create_app
from services.reservations.domain.model import VehicleInfo
from services.reservations.domain.service import ReservationService
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.ports import Actor
from urbanmove_shared.service_token import ISSUER_RESERVATION_EXPIRATION, ServiceTokenSigner, ServiceTokenVerifier

CLAVE_L1 = "e" * 32
TTL = timedelta(seconds=60)
BICI = str(uuid.UUID(int=10))


class Disponibilidad:
    """Siempre dice que BICI está libre: aquí solo importa la caducidad."""

    def get(self, vehicle_id):
        return VehicleInfo(vehicle_id, "bike", "AVAILABLE", str(uuid.UUID(int=1)))


@pytest.fixture
def entorno():
    clock, bus = FixedClock(), InMemoryBus()
    service = ReservationService(TableReservationRepository(InMemoryTransactionalTable(publisher=bus)),
                                 Disponibilidad(), bus, clock, TTL)
    app = create_app(service, JwtTokenVerifier("j" * 32, clock),
                     ServiceTokenVerifier(CLAVE_L1, ISSUER_RESERVATION_EXPIRATION, clock))
    with TestClient(app, base_url="http://reservations.test") as reservas:
        yield clock, bus, service, reservas


def l1(reservas, clock, clave=CLAVE_L1):
    return expire_due(reservas, ServiceTokenSigner(clave, ISSUER_RESERVATION_EXPIRATION, clock))


def ana(clock):
    return Actor(user_ref="ana", role="user", auth_time=clock.now())


def caducadas(bus):
    return [e.data["reservation_id"] for _, e in bus.published if e.event_type == "ReservationExpired"]


def test_una_reserva_sin_confirmar_caduca_a_los_60_s(entorno):
    clock, bus, service, reservas = entorno
    reserva = service.create(ana(clock), BICI)

    clock.advance(timedelta(seconds=59))
    assert l1(reservas, clock) == 0
    clock.advance(timedelta(seconds=2))
    assert l1(reservas, clock) == 1

    assert service.get(ana(clock), reserva.reservation_id).status == "EXPIRED"
    assert caducadas(bus) == [reserva.reservation_id]
    assert l1(reservas, clock) == 0  # repetirlo no caduca nada dos veces
    # El vehículo quedó libre por L1: la reserva nueva no tiene que caducar la anterior al entrar.
    assert service.create(ana(clock), BICI).status == "PENDING"
    assert caducadas(bus) == [reserva.reservation_id]


def test_una_confirmada_caduca_con_su_nuevo_plazo(entorno):
    clock, bus, service, reservas = entorno
    reserva = service.create(ana(clock), BICI)
    clock.advance(timedelta(seconds=30))
    service.confirm(ana(clock), reserva.reservation_id)  # el plazo vuelve a ser de 60 s desde ahora

    clock.advance(timedelta(seconds=45))  # 75 s desde que se creó
    assert l1(reservas, clock) == 0
    clock.advance(timedelta(seconds=16))
    assert l1(reservas, clock) == 1
    assert service.get(ana(clock), reserva.reservation_id).status == "EXPIRED"


def test_con_otra_clave_reservas_la_rechaza_y_l1_falla(entorno):
    clock, _, service, reservas = entorno
    reserva = service.create(ana(clock), BICI)
    clock.advance(timedelta(seconds=61))

    with pytest.raises(ExpirationFailed, match="401"):
        l1(reservas, clock, clave="otra-clave-de-32-bytes-como-minimo!!")
    assert service.get(ana(clock), reserva.reservation_id).status == "PENDING"


def test_l1_espera_mas_de_lo_que_reservas_tarda_y_menos_que_la_lambda():
    """Si Reservas tardara más que la espera de L1, L1 daría error con el trabajo hecho; y L1 tiene que
    acabar antes de los 30 s de la Lambda para que el fallo lo dé la llamada, no AWS cortándola."""
    assert handler.TIMEOUTS.read > PLAZO_EXPIRACION.total_seconds()
    assert handler.PLAZO_TOTAL_SEGUNDOS + handler.TIMEOUTS.read < 30
