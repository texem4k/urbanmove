"""Puertos propios de Perfiles. Los comunes (Clock...) están en `shared/`."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from services.profiles.domain.model import Profile
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import Actor


class ProfileRepository(Protocol):
    """Las lecturas deben ver siempre la última escritura (en DynamoDB, `ConsistentRead`)."""

    def find(self, user_ref: str) -> Profile | None: ...

    def save(self, profile: Profile, event: Envelope | None = None) -> None:
        """Guarda el perfil y su evento de forma atómica (outbox).

        Lanza ConcurrentUpdate si la versión guardada ya no es `profile.version`, o si choca con
        otra escritura en curso (en DynamoDB, `TransactionConflict`).
        """
        ...

    def deactivate(self, user_ref: str, ahora: datetime, event: Envelope) -> None:
        """Aplica `Profile.deactivated`, de forma atómica con su evento.

        Es un estado final, así que no depende de la versión guardada ni de que exista el perfil.
        Si ya estaba de baja no hace nada, tampoco emitir el evento.
        Lanza ConcurrentUpdate si choca con otra escritura en curso.
        """
        ...


class LoginEmail(Protocol):
    """El correo con el que se inicia sesión, del que es dueña Identidad."""

    def reserve(self, actor: Actor, email: str, current_password: str | None, profile_version: int) -> str:
        """Reserva el correo sin cambiar el login y devuelve el id del cambio, que el evento debe llevar.

        Repetirla con el mismo correo y la misma versión devuelve el mismo id.

        Lanza EmailUnavailable, WrongPassword, InvalidProfile, InvalidToken (de `shared`), ConcurrentUpdate,
        TooManyEmailChanges o IdentityUnavailable.
        """
        ...
