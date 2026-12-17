"""AccountRepository en memoria, para tests y desarrollo sin AWS."""
from __future__ import annotations

import dataclasses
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
            self._guardar(account, ocupar=account.email_hashes, liberar=frozenset())
        self._publisher.publish(TOPIC_DOMAIN, event)

    def replace(self, before: Account, after: Account) -> None:
        with self._lock:
            if self._accounts[before.user_ref].version != before.version:
                raise ConcurrentUpdate("la cuenta cambió mientras se procesaba la petición; repítela")
            self._guardar(after, ocupar=after.email_hashes - before.email_hashes,
                          liberar=before.email_hashes - after.email_hashes)

    def find_by_email_hash(self, email_hash: str) -> Account | None:
        with self._lock:
            return self._accounts.get(self._refs_by_email.get(email_hash, ""))

    def find_by_user_ref(self, user_ref: str) -> Account | None:
        with self._lock:
            return self._accounts.get(user_ref)

    def _guardar(self, account: Account, ocupar: frozenset[str], liberar: frozenset[str]) -> None:
        if any(email_hash in self._refs_by_email for email_hash in ocupar):
            raise EmailAlreadyRegistered("el correo ya está registrado")
        for email_hash in liberar:
            del self._refs_by_email[email_hash]
        self._refs_by_email.update(dict.fromkeys(ocupar, account.user_ref))
        self._accounts[account.user_ref] = dataclasses.replace(account, version=account.version + 1)
