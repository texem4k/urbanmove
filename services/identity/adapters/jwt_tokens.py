"""TokenService con JWT firmados con HS256 (PyJWT).

Claims: `sub` es el `user_ref` (nunca el identificador real), `role`, `auth_time` (cuándo se
introdujo la contraseña) y `type`, que impide usar un token para algo distinto de lo suyo.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from services.identity.domain.errors import InvalidToken
from services.identity.domain.model import Account, Session, Tokens
from urbanmove_shared.ports import Clock

ISSUER = "urbanmove-identity"
PROFILES_ISSUER = "urbanmove-profiles"  # firma sus llamadas con la misma clave, que los usuarios no tienen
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
        auth_time = self._clock.now()
        access, expires_in = self.issue_access(account, auth_time)
        refresh = self._firmar({"sub": account.user_ref, "type": "refresh", "sv": account.session_version},
                               auth_time, self._refresh_ttl)
        return Tokens(access_token=access, refresh_token=refresh, expires_in=expires_in)

    def issue_access(self, account: Account, auth_time: datetime) -> tuple[str, int]:
        claims = {"sub": account.user_ref, "role": account.role.value, "type": "access"}
        return self._firmar(claims, auth_time, self._access_ttl), int(self._access_ttl.total_seconds())

    def verify_access(self, token: str) -> str:
        return self._verificar(token, "access")["sub"]

    def verify_refresh(self, token: str) -> Session:
        claims = self._verificar(token, "refresh")
        if type(claims.get("sv")) is not int:
            raise InvalidToken("token no válido")
        return Session(claims["sub"], datetime.fromtimestamp(claims["auth_time"], timezone.utc), claims["sv"])

    def verify_service(self, token: str) -> None:
        self._verificar(token, "service", PROFILES_ISSUER)

    def _verificar(self, token: str, tipo: str, issuer: str = ISSUER) -> dict[str, Any]:
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], issuer=issuer,
                # Las fechas se comprueban abajo con nuestro reloj, para poder fijarlo en los tests.
                options={"require": ["exp", "iss"], "verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError:
            raise InvalidToken("token no válido") from None
        if claims.get("type") != tipo or claims["exp"] <= self._clock.now().timestamp():
            raise InvalidToken("token no válido")
        return claims

    def _firmar(self, claims: dict[str, Any], auth_time: datetime, ttl: timedelta) -> str:
        ahora = self._clock.now()
        comunes = {"iss": ISSUER, "iat": ahora, "exp": ahora + ttl, "jti": str(uuid.uuid4()),
                   "auth_time": int(auth_time.timestamp())}
        return jwt.encode(claims | comunes, self._key, algorithm=ALGORITHM)
