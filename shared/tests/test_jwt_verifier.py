from datetime import datetime, timedelta, timezone

import jwt
import pytest

from urbanmove_shared.adapters.jwt_verifier import JwtTokenVerifier
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.ports import Actor, InvalidToken, TokenVerifier

CLAVE = "j" * 32
AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)
CLAIMS = {"sub": "leo", "role": "maintenance", "type": "access", "iss": "urbanmove-identity",
          "auth_time": int(AHORA.timestamp()), "exp": AHORA + timedelta(minutes=15)}


@pytest.fixture
def reloj():
    return FixedClock(AHORA)


@pytest.fixture
def verificador(reloj):
    return JwtTokenVerifier(CLAVE, reloj)


def firmar(claims, key=CLAVE, algorithm="HS256"):
    return jwt.encode(claims, key, algorithm=algorithm)


def test_token_valido(verificador):
    assert isinstance(verificador, TokenVerifier)
    token = firmar(CLAIMS)
    actor = verificador.verify_access(token)
    assert actor == Actor("leo", "maintenance", AHORA)
    assert actor.access_token == token  # la igualdad no lo compara
    assert token not in repr(actor)


def test_caduca_segun_nuestro_reloj(verificador, reloj):
    token = firmar(CLAIMS)
    reloj.advance(timedelta(minutes=15))
    with pytest.raises(InvalidToken):
        verificador.verify_access(token)


@pytest.mark.parametrize("token", [
    "", "no.es.jwt", firmar(CLAIMS, key="x" * 32), firmar(CLAIMS, key=None, algorithm="none"),
    firmar(CLAIMS | {"type": "refresh"}), firmar(CLAIMS | {"iss": "otro"}),
    *[firmar({k: v for k, v in CLAIMS.items() if k != falta}) for falta in CLAIMS]])
def test_token_invalido(verificador, token):
    with pytest.raises(InvalidToken):
        verificador.verify_access(token)


def test_clave_corta(reloj):
    with pytest.raises(ValueError):
        JwtTokenVerifier("corta", reloj)
