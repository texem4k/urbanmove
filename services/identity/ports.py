"""Puertos propios de Identidad. Los comunes (Clock, SecretStore...) están en `shared/`."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from services.identity.domain.model import Account, LoginAttempts, Session, Tokens
from urbanmove_shared.envelope import Envelope


class AccountRepository(Protocol):
    """Las lecturas deben ver siempre la última escritura (en DynamoDB, `ConsistentRead`)."""

    def create(self, account: Account, event: Envelope) -> None:
        """Guarda la cuenta, su correo y su evento de forma atómica (outbox).

        Lanza EmailAlreadyRegistered si el correo ya es de otra cuenta, y ConcurrentUpdate si
        choca con otra escritura en curso (en DynamoDB, `TransactionConflict`).
        """
        ...

    def replace(self, before: Account, after: Account) -> None:
        """Cambia `before` por `after`, y los correos que ocupa la cuenta, de forma atómica.

        Recibe las dos para saber qué correos ocupar y cuáles liberar sin volver a leer.
        Lanza ConcurrentUpdate si la guardada ya no es `before` o choca con otra escritura en
        curso, y EmailAlreadyRegistered si algún correo nuevo es de otra cuenta. En ambos casos
        no cambia nada.
        """
        ...

    def find_by_email_hash(self, email_hash: str) -> Account | None:
        """La cuenta que ocupa ese correo, sea el del login o uno reservado."""
        ...

    def find_by_user_ref(self, user_ref: str) -> Account | None: ...

    def find_login_attempts(self, user_ref: str) -> LoginAttempts | None: ...

    def save_login_attempts(self, before: LoginAttempts, after: LoginAttempts) -> None:
        """Lanza ConcurrentUpdate si los guardados ya no son `before`. Nunca borra: a cero, se guardan a cero."""
        ...


class TokenService(Protocol):
    def issue(self, account: Account) -> Tokens:
        """Tokens de una sesión nueva, recién introducida la contraseña."""
        ...

    def issue_access(self, account: Account, auth_time: datetime) -> tuple[str, int]:
        """Devuelve el access token y los segundos que dura."""
        ...

    def verify_access(self, token: str) -> str:
        """Devuelve el `user_ref` o lanza InvalidToken."""
        ...

    def verify_refresh(self, token: str) -> Session:
        """Lanza InvalidToken si no es un refresh token válido."""
        ...

    def verify_service(self, token: str) -> None:
        """Comprueba que la petición viene de Perfiles, o lanza InvalidServiceToken."""
        ...
