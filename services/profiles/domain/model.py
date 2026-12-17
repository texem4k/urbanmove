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
    """`personal` es None hasta que el usuario rellena sus datos, y también tras la baja."""
    user_ref: str
    created_at: datetime
    updated_at: datetime
    personal: PersonalData | None = field(default=None, repr=False)
    active: bool = True
    version: int = 0  # 0 = aún sin guardar; el repositorio la sube en cada escritura

    def with_personal(self, personal: PersonalData, ahora: datetime) -> "Profile":
        return replace(self, personal=personal, updated_at=ahora)

    def deactivated(self, ahora: datetime) -> "Profile":
        """Baja lógica: queda la fila, sin ningún dato personal."""
        return replace(self, personal=None, active=False, updated_at=ahora)


@dataclass(frozen=True)
class Actor:
    """Quién hace la petición, según su access token."""
    user_ref: str
    role: str
    access_token: str = field(default="", repr=False)  # para actuar en su nombre ante Identidad
