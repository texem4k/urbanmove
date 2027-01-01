import pytest
from fastapi.testclient import TestClient

from services.reservations.main import build_app
from urbanmove_shared.config import ConfigError

ENV = {"BACKEND": "memory", "JWT_SIGNING_KEY": "j" * 32, "EXPIRATION_TOKEN_KEY": "e" * 32,
       "AVAILABILITY_URL": "http://availability", "RESOURCE_PREFIX": "test-main-"}


def test_arranca_en_memoria():
    with TestClient(build_app(ENV)) as client:
        assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("cambio", [
    {"BACKEND": ""},
    {"JWT_SIGNING_KEY": ""},
    {"EXPIRATION_TOKEN_KEY": ""},
    {"EXPIRATION_TOKEN_KEY": "j" * 32},  # la misma que la de los tokens de usuario
    {"AVAILABILITY_URL": ""},
    {"RESERVATION_TTL_SECONDS": "0"},
    {"RESERVATION_TTL_SECONDS": "un minuto"},
])
def test_configuracion_incorrecta(cambio):
    with pytest.raises(ConfigError):
        build_app(ENV | cambio)
