"""Perfiles e Identidad juntos: las dos API reales y sus eventos, sin red."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.identity import consumer as identity_consumer
from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.adapters.table_repository import TableAccountRepository
from services.identity.api import create_app as create_identity
from services.identity.domain import passwords
from services.identity.domain.service import IdentityService
from services.profiles import consumer as profiles_consumer
from services.profiles.adapters.http_identity import HttpLoginEmail
from services.profiles.adapters.table_repository import TableProfileRepository
from services.profiles.adapters.service_token import ServiceTokenSigner
from services.profiles.api import create_app as create_profiles
from services.profiles.domain.errors import ConcurrentUpdate
from services.profiles.domain.service import ProfileService
from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.consumer_loop import process_batch

VIEJO, NUEVO, PASSWORD = "ana@example.com", "nuevo@example.com", "una-clave-larga"


@pytest.fixture
def um(monkeypatch):
    monkeypatch.setattr(passwords, "_MEMORIA_KIB", 8)  # Argon2id es costoso a propósito
    monkeypatch.setattr(passwords, "_ITERACIONES", 1)
    clock, clave, clave_servicio = FixedClock(), "j" * 32, "s" * 32
    de_identity, de_profiles = InMemoryBus(), InMemoryBus()
    tokens = JwtTokenService(clave, clock, timedelta(minutes=15), timedelta(days=7), clave_servicio)
    identity_service = IdentityService(TableAccountRepository(InMemoryTransactionalTable(publisher=de_identity)), tokens, clock, "p" * 32)
    identity = TestClient(create_identity(identity_service, tokens))
    repo = TableProfileRepository(InMemoryTransactionalTable(publisher=de_profiles))
    profiles_service = ProfileService(repo, HttpLoginEmail(identity, ServiceTokenSigner(clave_servicio, clock)), clock)
    profiles = TestClient(create_profiles(profiles_service, JwtTokenVerifier(clave, clock)))

    def entrega_eventos():
        process_batch(de_identity, profiles_consumer.handler(profiles_service))
        process_batch(de_profiles, identity_consumer.handler(identity_service))

    def login(email):
        return identity.post("/auth/login", json={"email": email, "password": PASSWORD})

    user_ref = identity.post("/auth/register", json={"email": VIEJO, "password": PASSWORD}).json()["user_ref"]
    auth = {"Authorization": f"Bearer {login(VIEJO).json()['access_token']}"}

    def guardar(email, **otros):
        cuerpo = {"full_name": "Ana", "email": email} | otros
        return profiles.put(f"/profiles/{user_ref}", json=cuerpo, headers=auth)

    def estado():
        """Correo del perfil, y si se puede entrar con el viejo y con el nuevo."""
        perfil = profiles.get(f"/profiles/{user_ref}", headers=auth).json()["email"]
        return perfil, login(VIEJO).status_code == 200, login(NUEVO).status_code == 200

    entrega_eventos()
    assert guardar(VIEJO).status_code == 200  # el del login no pide contraseña
    entrega_eventos()
    return SimpleNamespace(guardar=guardar, estado=estado, entrega_eventos=entrega_eventos, repo=repo, login=login,
                           baja=lambda: profiles.delete(f"/profiles/{user_ref}", headers=auth),
                           registrar=lambda email: identity.post("/auth/register",
                                                                 json={"email": email, "password": PASSWORD}))


def test_el_cambio_de_correo_llega_al_login(um):
    assert um.guardar(NUEVO).json()["code"] == "wrong_password"
    assert um.guardar(NUEVO, current_password=PASSWORD).status_code == 200
    um.entrega_eventos()
    assert um.estado() == (NUEVO, False, True)


def test_si_falla_a_mitad_no_cambia_nada(um, monkeypatch):
    def falla(*_):
        raise ConcurrentUpdate("otra edición a la vez")

    with monkeypatch.context() as parche:
        parche.setattr(um.repo, "save", falla)
        assert um.guardar(NUEVO, current_password=PASSWORD).json()["code"] == "concurrent_update"
    um.entrega_eventos()
    assert um.estado() == (VIEJO, True, False)

    # Guardar con el correo antiguo no los separa, y repetir el cambio funciona.
    assert um.guardar(VIEJO, full_name="Ana Pérez").status_code == 200
    um.entrega_eventos()
    assert um.estado() == (VIEJO, True, False)
    assert um.guardar(NUEVO, current_password=PASSWORD).status_code == 200
    um.entrega_eventos()
    assert um.estado() == (NUEVO, False, True)


def test_una_reserva_que_no_se_guarda_no_ocupa_el_correo(um, monkeypatch):
    with monkeypatch.context() as parche:
        parche.setattr(um.repo, "save", lambda *_: (_ for _ in ()).throw(ConcurrentUpdate("otra edición")))
        for _ in range(3):  # los reintentos no suman reservas
            assert um.guardar(NUEVO, current_password=PASSWORD).json()["code"] == "concurrent_update"
    assert um.registrar(NUEVO).status_code == 409  # de momento, reservado
    assert um.guardar(VIEJO, full_name="Ana Pérez").status_code == 200  # otra edición gana esa versión
    um.entrega_eventos()
    assert um.registrar(NUEVO).status_code == 201
    assert um.estado()[:2] == (VIEJO, True)


@pytest.mark.parametrize("email", [
    " Ana@Example.COM ", "jose\u0301@example.com", "JOS\u00c9@EXAMPLE.COM", "J\u030cose@example.com",
    "\u0130a@example.com",
])
def test_los_dos_servicios_normalizan_igual_el_correo(um, email):
    assert um.guardar(email, current_password=PASSWORD).status_code == 200
    um.entrega_eventos()
    assert um.login(email).status_code == 200
    assert um.login(um.estado()[0]).status_code == 200


def test_la_baja_corta_el_login(um):
    assert um.baja().status_code == 204
    um.entrega_eventos()
    assert um.login(VIEJO).status_code == 401
