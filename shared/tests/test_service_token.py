from datetime import timedelta

import jwt
import pytest

from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.service_token import InvalidServiceToken, ServiceTokenSigner, ServiceTokenVerifier

CLAVE = "s" * 32
EMISOR = "urbanmove-prueba"


@pytest.fixture
def clock():
    return FixedClock()


def a_mano(clock, **cambios):
    ahora = clock.now()
    claims = {"iss": EMISOR, "type": "service", "iat": ahora, "exp": ahora + timedelta(seconds=60)} | cambios
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, CLAVE, algorithm="HS256")


def test_firma_y_verifica(clock):
    ServiceTokenVerifier(CLAVE, EMISOR, clock).verify(ServiceTokenSigner(CLAVE, EMISOR, clock).sign())


def test_caduca_a_los_60_segundos(clock):
    token = ServiceTokenSigner(CLAVE, EMISOR, clock).sign()
    clock.advance(timedelta(seconds=60))
    with pytest.raises(InvalidServiceToken):
        ServiceTokenVerifier(CLAVE, EMISOR, clock).verify(token)


@pytest.mark.parametrize("cambio", [
    {"iss": "otro-emisor"},
    {"type": "access"},
    {"iat": None},
    {"iat": "ayer"},
    {"exp": None},
    {"exp": "mañana"},
])
def test_rechaza_tokens_de_otra_pareja_o_incompletos(clock, cambio):
    with pytest.raises(InvalidServiceToken):
        ServiceTokenVerifier(CLAVE, EMISOR, clock).verify(a_mano(clock, **cambio))


def test_rechaza_vidas_largas_y_tokens_del_futuro(clock):
    verificador = ServiceTokenVerifier(CLAVE, EMISOR, clock)
    with pytest.raises(InvalidServiceToken):
        verificador.verify(a_mano(clock, exp=clock.now() + timedelta(hours=1)))
    with pytest.raises(InvalidServiceToken):
        verificador.verify(a_mano(clock, iat=clock.now() + timedelta(seconds=30),
                                  exp=clock.now() + timedelta(seconds=60)))
    verificador.verify(a_mano(clock, iat=clock.now() + timedelta(seconds=4)))  # desfase de relojes admitido


def test_rechaza_otra_clave_y_basura(clock):
    verificador = ServiceTokenVerifier(CLAVE, EMISOR, clock)
    with pytest.raises(InvalidServiceToken):
        verificador.verify(ServiceTokenSigner("o" * 32, EMISOR, clock).sign())
    for token in ("", "no-es-un-jwt"):
        with pytest.raises(InvalidServiceToken):
            verificador.verify(token)


def test_clave_demasiado_corta(clock):
    for clase in (ServiceTokenSigner, ServiceTokenVerifier):
        with pytest.raises(ValueError):
            clase("corta", EMISOR, clock)
