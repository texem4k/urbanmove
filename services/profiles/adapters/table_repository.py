"""ProfileRepository sobre la tabla transaccional de `shared`: DynamoDB en AWS, la tabla en memoria en los tests.

| PK                   | SK      | Qué es                                                  |
| PROFILE#<user_ref>   | PROFILE | El perfil. Los datos personales van en `personal` (JSON) |

Un único atributo JSON para los datos personales: vaciar un campo es una escritura más, y nadie
más lee esta tabla (plan §7.3). Nada se borra: la baja solo cambia `status`.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from typing import Any

from services.profiles.domain.errors import ConcurrentUpdate
from services.profiles.domain.model import PersonalData, Profile
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN
from urbanmove_shared.transactions import Operation, Put, TransactionalTable, TransactionCanceled, Update

ACTIVE, DEACTIVATED = "ACTIVE", "DEACTIVATED"
INTENTOS_BAJA = 3  # la baja no depende de la versión: si choca con una edición, se vuelve a intentar
_INMUTABLES = ("PK", "SK", "user_ref", "created_at")


def _clave(user_ref: str) -> tuple[str, str]:
    return f"PROFILE#{user_ref}", "PROFILE"


class TableProfileRepository:
    def __init__(self, table: TransactionalTable) -> None:
        self._table = table

    def find(self, user_ref: str) -> Profile | None:
        item = self._table.get(*_clave(user_ref))
        return to_profile(item) if item else None

    def save(self, profile: Profile, event: Envelope | None = None) -> None:
        self._escribir(self._guardar(profile), profile.updated_at, event)

    def deactivate(self, user_ref: str, ahora: datetime, event: Envelope) -> None:
        for _ in range(INTENTOS_BAJA):
            profile = self.find(user_ref) or Profile(user_ref, created_at=ahora, updated_at=ahora)
            if not profile.active:
                return
            try:
                self._escribir(self._guardar(profile.deactivated(ahora)), ahora, event)
                return
            except ConcurrentUpdate:
                continue
        raise ConcurrentUpdate("el perfil cambió mientras se procesaba la baja; repítela")

    @staticmethod
    def _guardar(profile: Profile) -> Operation:
        """Un perfil nuevo (versión 0) solo se crea si no existe; uno leído, solo si nadie lo cambió después."""
        item = profile_item(profile, profile.version + 1)
        if profile.version == 0:
            return Put(item, if_not_exists=True)
        cambios = {k: v for k, v in item.items() if k not in _INMUTABLES}
        return Update(*_clave(profile.user_ref), cambios, expect={"version": profile.version})

    def _escribir(self, op: Operation, ahora: datetime, event: Envelope | None) -> None:
        try:
            if event is None:
                self._table.transact_write([op])
            else:
                transact_with_event(self._table, [op], TOPIC_DOMAIN, event, ahora)
        except TransactionCanceled:
            raise ConcurrentUpdate("el perfil cambió mientras se procesaba la petición; repítela") from None


def profile_item(profile: Profile, version: int) -> dict[str, Any]:
    pk, sk = _clave(profile.user_ref)
    item: dict[str, Any] = {
        "PK": pk, "SK": sk, "user_ref": profile.user_ref, "status": ACTIVE if profile.active else DEACTIVATED,
        "personal": json.dumps(asdict(profile.personal) if profile.personal else None, ensure_ascii=False),
        "created_at": profile.created_at.isoformat(), "updated_at": profile.updated_at.isoformat(),
        "email_change_id": profile.email_change_id or "",  # "" en vez de nulo: la tabla no guarda nulos
        "version": version,
    }
    if profile.deactivated_at is not None:  # no se añade antes de la baja: la tabla no guarda nulos
        item["deactivated_at"] = profile.deactivated_at.isoformat()
    return item


def to_profile(item: dict[str, Any]) -> Profile:
    personal = json.loads(item["personal"])
    return Profile(
        user_ref=item["user_ref"], created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]),
        personal=PersonalData(**personal) if personal else None, active=item["status"] == ACTIVE,
        deactivated_at=datetime.fromisoformat(item["deactivated_at"]) if "deactivated_at" in item else None,
        email_change_id=item["email_change_id"] or None, version=item["version"],
    )
