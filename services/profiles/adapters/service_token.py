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
    """Firma con `SERVICE_TOKEN_KEY`, que solo tienen Perfiles e Identidad: ni un usuario ni otro servicio
    pueden fabricarlo. Identidad rechaza los que vivan más de 60 s."""

    def __init__(self, key: str, clock: Clock) -> None:
        self._key = key
        self._clock = clock

    def sign(self) -> str:
        ahora = self._clock.now()
        claims = {"iss": ISSUER, "type": "service", "iat": ahora, "exp": ahora + DURACION}
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)
