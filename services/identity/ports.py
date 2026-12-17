"""Puertos propios de Identidad. Los comunes (Clock, SecretStore...) están en `shared/`."""
from __future__ import annotations

from typing import Protocol

from services.identity.domain.model import Account, Tokens
from urbanmove_shared.envelope import Envelope


class AccountRepository(Protocol):
    def create(self, account: Account, event: Envelope) -> None:
        """Guarda la cuenta y su evento de forma atómica (outbox).

        Lanza EmailAlreadyRegistered si el correo ya existe, también con altas simultáneas.
        """
        ...

    def find_by_email_hash(self, email_hash: str) -> Account | None: ...

    def find_by_user_ref(self, user_ref: str) -> Account | None: ...

    def change_email(self, account: Account, new_email_hash: str) -> None:
        """Cambia el correo de forma atómica y libera el anterior.

        Lanza EmailAlreadyRegistered si el nuevo es de otra cuenta, y ConcurrentUpdate si
        `account` ya no es la versión guardada.
        """
        ...

    def save_deactivated(self, account: Account) -> None:
        """Sustituye la cuenta por su versión de baja y libera el correo."""
        ...


class TokenService(Protocol):
    def issue(self, account: Account) -> Tokens: ...

    def issue_access(self, account: Account) -> tuple[str, int]:
        """Devuelve el access token y los segundos que dura."""
        ...

    def verify_access(self, token: str) -> str:
        """Devuelve el `user_ref` o lanza InvalidToken."""
        ...

    def verify_refresh(self, token: str) -> str:
        """Devuelve el `user_ref` o lanza InvalidToken."""
        ...
