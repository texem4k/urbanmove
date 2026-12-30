"""Modelo de Identidad."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum


class Role(str, Enum):
    USER = "user"
    MAINTENANCE = "maintenance"
    ADMIN = "admin"


@dataclass(frozen=True)
class Session:
    """Lo que dice un refresh token válido."""
    user_ref: str
    auth_time: datetime  # cuándo se introdujo la contraseña; renovar el token no lo cambia
    session_version: int  # la de la cuenta al hacer login; si después cambia, la sesión está cerrada


@dataclass(frozen=True)
class EmailChange:
    """Correo reservado para la cuenta, que aún no sirve para entrar.

    Se activa cuando llega un evento de Perfiles que lo da como vigente. Se descarta en cuanto Identidad
    sabe que se guardó esa versión del perfil, o una posterior, sin él: ya no puede confirmarse.
    """
    change_id: str
    email_hash: str = field(repr=False)
    profile_version: int  # versión del perfil que se estaba editando: ordena los cambios


@dataclass(frozen=True)
class Account:
    """Una cuenta. Los datos personales están en Perfiles: aquí el correo es solo un HMAC.

    `user_id` no sale de este servicio. Los demás conocen al usuario por `user_ref`.
    """
    user_ref: str
    role: Role
    created_at: datetime
    user_id: str = field(repr=False)
    email_hash: str = field(repr=False)
    password_hash: str = field(repr=False)
    active: bool = True
    email_changes: tuple[EmailChange, ...] = ()
    profile_version_seen: int = -1  # la última versión del perfil que Perfiles avisó de haber guardado
    deactivated_at: datetime | None = None
    session_version: int = 0  # subirla cierra todas las sesiones: los refresh tokens llevan la suya
    version: int = 0  # 0 = aún sin guardar; el repositorio la sube en cada escritura

    @property
    def email_hashes(self) -> frozenset[str]:
        """Correos que ninguna otra cuenta puede usar: el del login y los reservados.

        Una cuenta de baja conserva sus datos, pero ya no ocupa ninguno: la persona puede volver
        a registrarse, y será una cuenta nueva.
        """
        if not self.active:
            return frozenset()
        return frozenset({self.email_hash} | {change.email_hash for change in self.email_changes})

    def with_email_reserved(self, email_hash: str, profile_version: int,
                            nuevo_id: str) -> tuple["Account", str]:
        """Añade la reserva y devuelve su id. Si ya hay una del mismo correo sobre la misma versión,
        devuelve esa: así un reintento no suma reservas, y dos peticiones iguales comparten el id."""
        for change in self.email_changes:
            if (change.email_hash, change.profile_version) == (email_hash, profile_version):
                return self, change.change_id
        change = EmailChange(nuevo_id, email_hash, profile_version)
        return replace(self, email_changes=(*self.email_changes, change)), nuevo_id

    def with_profile_saved(self, profile_version: int, change_id: str | None) -> "Account":
        """Perfiles guardó la versión `profile_version` del perfil, con el correo del cambio `change_id`.

        Perfiles solo puede guardar una vez sobre cada versión, así que las reservas sobre esa versión o
        una anterior ya no pueden confirmarse: se descartan. Si `change_id` sigue reservado, se activa;
        si no, ya se activó o lo superó otro guardado posterior.
        Así el resultado es el mismo aunque los eventos lleguen desordenados o repetidos.
        """
        email_hash = next((change.email_hash for change in self.email_changes if change.change_id == change_id),
                          self.email_hash)
        vigentes = tuple(change for change in self.email_changes if change.profile_version > profile_version)
        return replace(self, email_hash=email_hash, email_changes=vigentes,
                       profile_version_seen=max(self.profile_version_seen, profile_version))

    def with_sessions_revoked(self) -> "Account":
        return replace(self, session_version=self.session_version + 1)

    def deactivated(self, ahora: datetime) -> "Account":
        """Baja lógica: se marca y se conservan los datos, salvo el hash de la contraseña.

        El hash se vacía porque, tras la baja, nadie lo vuelve a leer (login y reserva de correo
        rechazan antes la cuenta inactiva, y no hay reactivación) y solo sería un riesgo: con la tabla
        filtrada se podrían probar contraseñas sin límite, y mucha gente las repite en otros sitios.
        OJO: se aparta del plan (§8), que pide destruir la relación entre la persona y su seudónimo.
        """
        return replace(self, active=False, deactivated_at=ahora, password_hash="")


@dataclass(frozen=True)
class LoginAttempts:
    """Intentos de login de una cuenta en la ventana actual.

    Cada intento se anota antes de comprobar la contraseña, y un login correcto los pone a cero.
    Así, aunque lleguen muchos a la vez, solo se comprueban tantos como permite el límite.
    """
    user_ref: str
    failures: int = 0  # intentos de la ventana que no acabaron en un login correcto
    window_start: datetime | None = None
    blocked_until: datetime | None = None
    version: int = 0  # 0 = aún sin guardar; el repositorio la sube en cada escritura

    def blocked(self, ahora: datetime) -> bool:
        return self.blocked_until is not None and ahora < self.blocked_until

    def with_attempt(self, ahora: datetime, ventana: timedelta) -> "LoginAttempts":
        if self.window_start is None or ahora - self.window_start >= ventana:
            return replace(self, failures=1, window_start=ahora, blocked_until=None)
        return replace(self, failures=self.failures + 1)

    def with_block(self, ahora: datetime, duracion: timedelta) -> "LoginAttempts":
        return replace(self, failures=0, window_start=ahora, blocked_until=ahora + duracion)

    def cleared(self) -> "LoginAttempts":
        return replace(self, failures=0, window_start=None, blocked_until=None)


@dataclass(frozen=True)
class Tokens:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_in: int  # segundos de vida del access token
