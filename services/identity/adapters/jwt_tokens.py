"""TokenService con JWT firmados con HS256 (PyJWT).

Claims: `sub` es el `user_ref` (nunca el identificador real), `role`, y `type`, que impide
usar un refresh token como si fuera de acceso.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import jwt

from services.identity.domain.errors import InvalidToken
from services.identity.domain.model import Account, Tokens
from urbanmove_shared.ports import Clock

ISSUER = "urbanmove-identity"
ALGORITHM = "HS256"
LONGITUD_MINIMA_CLAVE = 32  # bytes


class JwtTokenService:
    def __init__(self, key: str, clock: Clock, access_ttl: timedelta, refresh_ttl: timedelta) -> None:
        if len(key.encode()) < LONGITUD_MINIMA_CLAVE:
            raise ValueError(f"la clave de firma necesita al menos {LONGITUD_MINIMA_CLAVE} bytes")
        self._key = key
        self._clock = clock
        self._access_ttl = access_ttl
        self._refresh_ttl = refresh_ttl

    def issue(self, account: Account) -> Tokens:
        access, expires_in = self.issue_access(account)
        refresh = self._firmar({"sub": account.user_ref, "type": "refresh"}, self._refresh_ttl)
        return Tokens(access_token=access, refresh_token=refresh, expires_in=expires_in)

    def issue_access(self, account: Account) -> tuple[str, int]:
        claims = {"sub": account.user_ref, "role": account.role.value, "type": "access"}
        return self._firmar(claims, self._access_ttl), int(self._access_ttl.total_seconds())

    def verify_access(self, token: str) -> str:
        return self._verificar(token, "access")

    def verify_refresh(self, token: str) -> str:
        return self._verificar(token, "refresh")

    def _verificar(self, token: str, tipo: str) -> str:
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], issuer=ISSUER,
                # Las fechas se comprueban abajo con nuestro reloj, para poder fijarlo en los tests.
                options={"require": ["sub", "exp", "iss"], "verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError:
            raise InvalidToken("token no válido") from None
        if claims.get("type") != tipo or claims["exp"] <= self._clock.now().timestamp():
            raise InvalidToken("token no válido")
        return claims["sub"]

    def _firmar(self, claims: dict[str, str], ttl: timedelta) -> str:
        ahora = self._clock.now()
        comunes = {"iss": ISSUER, "iat": ahora, "exp": ahora + ttl, "jti": str(uuid.uuid4())}
        return jwt.encode(claims | comunes, self._key, algorithm=ALGORITHM)
