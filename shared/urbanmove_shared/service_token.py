"""Token con el que un servicio (o una Lambda) se identifica ante otro, distinto del token del usuario.

Cada pareja de servicios usa su propia clave y su propio `issuer`: quien tiene la clave de una pareja
no puede fabricar tokens para otra. Se firma uno por llamada y vive como mucho 60 s.

Hoy lo usan Reservas y L1 (`EXPIRATION_TOKEN_KEY`, `ISSUER_RESERVATION_EXPIRATION`). Perfiles e Identidad
tienen su propia copia de esta lógica, anterior a este módulo.
"""
from __future__ import annotations

from datetime import timedelta

import jwt

from urbanmove_shared.ports import Clock

ALGORITHM = "HS256"
TYPE = "service"
LONGITUD_MINIMA_CLAVE = 32  # bytes
VIDA = timedelta(seconds=60)
DESFASE_RELOJES = timedelta(seconds=5)  # quien firma y quien verifica corren en máquinas distintas

# Emisores de cada pareja: quien firma y quien verifica tienen que usar el mismo.
ISSUER_RESERVATION_EXPIRATION = "urbanmove-reservation-expiration"  # L1 -> Reservas


class InvalidServiceToken(Exception):
    """El token de servicio falta o no es válido: es un fallo de configuración, no del usuario."""
    code = "invalid_service_token"


def _comprobar_clave(key: str) -> None:
    if len(key.encode()) < LONGITUD_MINIMA_CLAVE:
        raise ValueError(f"la clave de servicio necesita al menos {LONGITUD_MINIMA_CLAVE} bytes")


class ServiceTokenSigner:
    def __init__(self, key: str, issuer: str, clock: Clock) -> None:
        _comprobar_clave(key)
        self._key, self._issuer, self._clock = key, issuer, clock

    def sign(self) -> str:
        ahora = self._clock.now()
        claims = {"iss": self._issuer, "type": TYPE, "iat": ahora, "exp": ahora + VIDA}
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)


class ServiceTokenVerifier:
    """Acepta solo tokens de `issuer`, firmados con `key`, con `iat` y que vivan como mucho `VIDA`."""

    def __init__(self, key: str, issuer: str, clock: Clock) -> None:
        _comprobar_clave(key)
        self._key, self._issuer, self._clock = key, issuer, clock

    def verify(self, token: str) -> None:
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], issuer=self._issuer,
                # Las fechas se comprueban abajo con nuestro reloj, para poder fijarlo en los tests.
                options={"require": ["exp", "iat", "iss"], "verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError:
            raise InvalidServiceToken("token de servicio no válido") from None
        ahora = self._clock.now().timestamp()
        emitido, caduca = claims["iat"], claims["exp"]
        # Sin `iat` fiable no se sabe cuánto vive: un token robado con una caducidad lejana valdría siempre.
        if (claims.get("type") != TYPE or type(emitido) not in (int, float) or type(caduca) not in (int, float)
                or caduca <= ahora or emitido > ahora + DESFASE_RELOJES.total_seconds()
                or caduca - emitido > VIDA.total_seconds()):
            raise InvalidServiceToken("token de servicio no válido")
