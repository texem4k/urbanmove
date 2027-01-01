"""TokenService con JWT firmados con HS256 (PyJWT).

Claims: `sub` es el `user_ref` (nunca el identificador real), `role`, `auth_time` (cuándo se
introdujo la contraseña) y `type`, que impide usar un token para algo distinto de lo suyo.

El token de servicio de Perfiles va firmado con otra clave, `SERVICE_TOKEN_KEY`, que solo tienen
Perfiles e Identidad: los servicios que solo validan tokens de usuario no pueden fabricarlo.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from services.identity.domain.errors import InvalidServiceToken, InvalidToken
from services.identity.domain.model import Account, Session, Tokens
from urbanmove_shared.ports import Clock

ISSUER = "urbanmove-identity"
PROFILES_ISSUER = "urbanmove-profiles"
ALGORITHM = "HS256"
LONGITUD_MINIMA_CLAVE = 32  # bytes
VIDA_MAXIMA_SERVICIO = timedelta(seconds=60)  # Perfiles firma uno por llamada
DESFASE_RELOJES = timedelta(seconds=5)  # Perfiles e Identidad corren en máquinas distintas


class JwtTokenService:
    def __init__(self, key: str, clock: Clock, access_ttl: timedelta, refresh_ttl: timedelta,
                 service_key: str) -> None:
        for nombre, clave in (("de firma", key), ("de servicio", service_key)):
            if len(clave.encode()) < LONGITUD_MINIMA_CLAVE:
                raise ValueError(f"la clave {nombre} necesita al menos {LONGITUD_MINIMA_CLAVE} bytes")
        if service_key == key:
            raise ValueError("la clave de servicio debe ser distinta de la de firma")
        if not timedelta(0) < access_ttl <= refresh_ttl:
            raise ValueError("la vida del access token debe ser positiva y no mayor que la del refresh token")
        self._key = key
        self._service_key = service_key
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
        return self._verificar_usuario(token, "access")["sub"]

    def verify_refresh(self, token: str) -> Session:
        claims = self._verificar_usuario(token, "refresh")
        if type(claims.get("sv")) is not int:
            raise InvalidToken("token no válido")
        return Session(claims["sub"], datetime.fromtimestamp(claims["auth_time"], timezone.utc), claims["sv"])

    def verify_service(self, token: str) -> None:
        try:
            claims = self._verificar(token, "service", PROFILES_ISSUER, self._service_key)
        except InvalidToken:
            raise InvalidServiceToken("token de servicio no válido") from None
        ahora = self._clock.now().timestamp()
        emitido = claims.get("iat")
        # Sin `iat` no se sabe cuánto vive: un token robado con una caducidad lejana valdría para siempre.
        if (type(emitido) not in (int, float) or emitido > ahora + DESFASE_RELOJES.total_seconds()
                or claims["exp"] - emitido > VIDA_MAXIMA_SERVICIO.total_seconds()):
            raise InvalidServiceToken("token de servicio no válido")

    def _verificar_usuario(self, token: str, tipo: str) -> dict[str, Any]:
        """Un token bien firmado al que le falta un claim se rechaza aquí, y no da un 500 más adelante."""
        claims = self._verificar(token, tipo, ISSUER, self._key)
        if not isinstance(claims.get("sub"), str) or not claims["sub"] or type(claims.get("auth_time")) is not int:
            raise InvalidToken("token no válido")
        return claims

    def _verificar(self, token: str, tipo: str, issuer: str, key: str) -> dict[str, Any]:
        try:
            claims = jwt.decode(
                token, key, algorithms=[ALGORITHM], issuer=issuer,
                # Las fechas se comprueban abajo con nuestro reloj, para poder fijarlo en los tests.
                options={"require": ["exp", "iss"], "verify_exp": False, "verify_iat": False},
            )
        except jwt.PyJWTError:
            raise InvalidToken("token no válido") from None
        if (claims.get("type") != tipo or type(claims["exp"]) not in (int, float)
                or claims["exp"] <= self._clock.now().timestamp()):
            raise InvalidToken("token no válido")
        return claims

    def _firmar(self, claims: dict[str, Any], auth_time: datetime, ttl: timedelta) -> str:
        ahora = self._clock.now()
        comunes = {"iss": ISSUER, "iat": ahora, "exp": ahora + ttl, "jti": str(uuid.uuid4()),
                   "auth_time": int(auth_time.timestamp())}
        return jwt.encode(claims | comunes, self._key, algorithm=ALGORITHM)
