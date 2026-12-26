"""TokenVerifier: valida en local los access tokens que firma Identidad (plan §3.3).

Sirve igual para los backends memory y aws: no habla con nadie, solo necesita la clave.
Requiere PyJWT: pip install "urbanmove-shared[web]".
"""
from __future__ import annotations

from datetime import datetime, timezone

import jwt

from urbanmove_shared.ports import Actor, Clock, InvalidToken

# Contrato con Identidad
ISSUER = "urbanmove-identity"
ALGORITHM = "HS256"
LONGITUD_MINIMA_CLAVE = 32  # bytes


class JwtTokenVerifier:
    def __init__(self, key: str, clock: Clock) -> None:
        if len(key.encode()) < LONGITUD_MINIMA_CLAVE:
            raise ValueError(f"la clave de firma necesita al menos {LONGITUD_MINIMA_CLAVE} bytes")
        self._key = key
        self._clock = clock

    def verify_access(self, token: str) -> Actor:
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], issuer=ISSUER,
                # La caducidad se comprueba abajo con nuestro reloj, para poder fijarlo en los tests.
                options={"require": ["sub", "role", "auth_time", "exp", "iss"],
                         "verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError:
            raise InvalidToken("token no válido") from None
        if claims.get("type") != "access" or claims["exp"] <= self._clock.now().timestamp():
            raise InvalidToken("token no válido")
        return Actor(user_ref=claims["sub"], role=claims["role"],
                     auth_time=datetime.fromtimestamp(claims["auth_time"], timezone.utc),
                     access_token=token)
