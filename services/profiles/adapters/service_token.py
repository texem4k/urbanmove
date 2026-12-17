"""Token con el que Perfiles se identifica ante Identidad, distinto del token del usuario."""
from __future__ import annotations

from datetime import timedelta

import jwt

from urbanmove_shared.ports import Clock

# Contrato con Identidad
ISSUER = "urbanmove-profiles"
ALGORITHM = "HS256"
DURACION = timedelta(seconds=60)  # se firma uno para cada llamada


class ServiceTokenSigner:
    """Firma con la clave de los JWT, que solo tienen los servicios: un usuario no puede fabricarlo."""

    def __init__(self, key: str, clock: Clock) -> None:
        self._key = key
        self._clock = clock

    def sign(self) -> str:
        claims = {"iss": ISSUER, "type": "service", "exp": self._clock.now() + DURACION}
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)
