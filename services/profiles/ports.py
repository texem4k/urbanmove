"""Puertos propios de Perfiles. Los comunes (Clock...) están en `shared/`."""
from __future__ import annotations

from typing import Protocol

from services.profiles.domain.model import Actor, Profile
from urbanmove_shared.envelope import Envelope


class ProfileRepository(Protocol):
    def find(self, user_ref: str) -> Profile | None: ...

    def save(self, profile: Profile, event: Envelope | None = None) -> None:
        """Guarda el perfil y su evento de forma atómica (outbox).

        Lanza ConcurrentUpdate si la versión guardada ya no es `profile.version`.
        """
        ...


class LoginEmail(Protocol):
    """El correo con el que se inicia sesión, del que es dueña Identidad."""

    def change(self, actor: Actor, email: str, current_password: str | None) -> None:
        """Si ya es ese correo no hace nada, así que se puede repetir.

        Lanza EmailUnavailable, WrongPassword, InvalidProfile, NotAuthenticated o IdentityUnavailable.
        """
        ...


class TokenVerifier(Protocol):
    def verify_access(self, token: str) -> Actor:
        """Lanza NotAuthenticated si el token no es un access token válido."""
        ...
