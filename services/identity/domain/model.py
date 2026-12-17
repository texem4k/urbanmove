"""Modelo de Identidad."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum


class Role(str, Enum):
    USER = "user"
    MAINTENANCE = "maintenance"
    ADMIN = "admin"


@dataclass(frozen=True)
class Account:
    """Una cuenta. Los datos personales están en Perfiles: aquí el correo es solo un HMAC.

    `user_id` no sale de este servicio. Los demás conocen al usuario por `user_ref`.
    """
    user_ref: str
    role: Role
    created_at: datetime
    user_id: str | None = field(repr=False)
    email_hash: str | None = field(repr=False)
    password_hash: str | None = field(repr=False)
    active: bool = True

    def deactivated(self) -> "Account":
        """Baja lógica: queda la fila, pero ya no hay forma de saber de quién era el seudónimo."""
        return replace(self, active=False, user_id=None, email_hash=None, password_hash=None)


@dataclass(frozen=True)
class Tokens:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_in: int  # segundos de vida del access token
