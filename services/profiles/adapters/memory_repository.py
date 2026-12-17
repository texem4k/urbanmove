"""ProfileRepository en memoria, para tests y desarrollo sin AWS."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from threading import Lock

from services.profiles.domain.errors import ConcurrentUpdate
from services.profiles.domain.model import Profile
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import TOPIC_DOMAIN, EventPublisher


class InMemoryProfileRepository:
    """Publica el evento al guardar: hace el papel de DynamoDB Streams + `outbox-relay`."""

    def __init__(self, publisher: EventPublisher) -> None:
        self._publisher = publisher
        self._profiles: dict[str, Profile] = {}
        self._lock = Lock()  # FastAPI atiende los endpoints síncronos en varios hilos

    def find(self, user_ref: str) -> Profile | None:
        with self._lock:
            return self._profiles.get(user_ref)

    def save(self, profile: Profile, event: Envelope | None = None) -> None:
        with self._lock:
            guardado = self._profiles.get(profile.user_ref)
            if (guardado.version if guardado else 0) != profile.version:
                raise ConcurrentUpdate("el perfil cambió mientras se procesaba la petición; repítela")
            self._profiles[profile.user_ref] = replace(profile, version=profile.version + 1)
        if event:
            self._publisher.publish(TOPIC_DOMAIN, event)

    def deactivate(self, user_ref: str, ahora: datetime, event: Envelope) -> None:
        with self._lock:
            profile = self._profiles.get(user_ref) or Profile(user_ref, created_at=ahora, updated_at=ahora)
            if not profile.active:
                return
            self._profiles[user_ref] = replace(profile.deactivated(ahora), version=profile.version + 1)
        self._publisher.publish(TOPIC_DOMAIN, event)
