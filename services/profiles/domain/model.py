"""Modelo de Perfiles: el único servicio con datos identificativos (plan §8)."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime


@dataclass(frozen=True)
class PersonalData:
    full_name: str = field(repr=False)
    email: str = field(repr=False)
    phone: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Profile:
    """`personal` es None hasta que el usuario rellena sus datos."""
    user_ref: str
    created_at: datetime
    updated_at: datetime
    personal: PersonalData | None = field(default=None, repr=False)
    active: bool = True
    deactivated_at: datetime | None = None
    version: int = 0  # 0 = aún sin guardar; el repositorio la sube en cada escritura

    def with_personal(self, personal: PersonalData, ahora: datetime) -> "Profile":
        return replace(self, personal=personal, updated_at=ahora)

    def deactivated(self, ahora: datetime) -> "Profile":
        """Baja lógica: se marca, sin borrar ningún dato.

        OJO: se aparta del plan (§8), que pide anonimizar el perfil. Los datos personales siguen
        guardados, aunque la API deja de mostrarlos.
        """
        return replace(self, active=False, deactivated_at=ahora)


@dataclass(frozen=True)
class Actor:
    """Quién hace la petición, según su access token."""
    user_ref: str
    role: str
    auth_time: datetime  # cuándo introdujo la contraseña; renovar el token no lo cambia
    access_token: str = field(default="", repr=False)  # para actuar en su nombre ante Identidad
