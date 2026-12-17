"""AccountRepository en memoria, para tests y desarrollo sin AWS."""
from __future__ import annotations

from dataclasses import replace
from threading import Lock

from services.identity.domain.errors import ConcurrentUpdate, EmailAlreadyRegistered
from services.identity.domain.model import Account
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import TOPIC_DOMAIN, EventPublisher


class InMemoryAccountRepository:
    """Publica el evento al guardar: hace el papel de DynamoDB Streams + `outbox-relay`."""

    def __init__(self, publisher: EventPublisher) -> None:
        self._publisher = publisher
        self._accounts: dict[str, Account] = {}      # por user_ref
        self._refs_by_email: dict[str, str] = {}     # email_hash -> user_ref
        self._lock = Lock()  # FastAPI atiende los endpoints síncronos en varios hilos

    def create(self, account: Account, event: Envelope) -> None:
        with self._lock:
            if account.email_hash in self._refs_by_email:
                raise EmailAlreadyRegistered("el correo ya está registrado")
            self._refs_by_email[account.email_hash] = account.user_ref
            self._accounts[account.user_ref] = account
        self._publisher.publish(TOPIC_DOMAIN, event)

    def find_by_email_hash(self, email_hash: str) -> Account | None:
        with self._lock:
            return self._accounts.get(self._refs_by_email.get(email_hash, ""))

    def find_by_user_ref(self, user_ref: str) -> Account | None:
        with self._lock:
            return self._accounts.get(user_ref)

    def change_email(self, account: Account, new_email_hash: str) -> None:
        with self._lock:
            if self._accounts.get(account.user_ref) != account:
                raise ConcurrentUpdate("la cuenta cambió mientras se procesaba la petición; repítela")
            if new_email_hash in self._refs_by_email:
                raise EmailAlreadyRegistered("el correo ya está registrado")
            del self._refs_by_email[account.email_hash]
            self._refs_by_email[new_email_hash] = account.user_ref
            self._accounts[account.user_ref] = replace(account, email_hash=new_email_hash)

    def save_deactivated(self, account: Account) -> None:
        with self._lock:
            self._refs_by_email = {email_hash: ref for email_hash, ref in self._refs_by_email.items()
                                   if ref != account.user_ref}
            self._accounts[account.user_ref] = account
