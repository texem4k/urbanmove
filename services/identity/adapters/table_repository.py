"""AccountRepository sobre la tabla transaccional de `shared`: DynamoDB en AWS, la tabla en memoria en los tests.

| PK                   | SK      | Qué es                                                         |
| ACCOUNT#<user_ref>   | ACCOUNT | La cuenta. Las reservas de correo van en `email_changes` (JSON) |
| EMAIL#<email_hash>   | EMAIL   | Candado: quién ocupa el correo (`ACTIVE`) o que quedó libre (`RELEASED`) |
| ATTEMPTS#<user_ref>  | LOGIN   | Intentos de login de la ventana actual y bloqueo                |

Nada se borra: un correo liberado pasa a `RELEASED`, y quien lo use después reutiliza el elemento.
La tabla solo guarda texto y enteros: las fechas van en ISO 8601 y `active` como `status`.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from services.identity.domain.errors import ConcurrentUpdate, EmailAlreadyRegistered
from services.identity.domain.model import Account, EmailChange, LoginAttempts, Role
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN
from urbanmove_shared.transactions import (ConditionCheck, Operation, Put, TransactionalTable,
                                           TransactionCanceled, Update)

ACTIVE, DEACTIVATED, RELEASED = "ACTIVE", "DEACTIVATED", "RELEASED"
_INMUTABLES = ("PK", "SK", "user_ref", "user_id", "created_at")


def _cuenta(user_ref: str) -> tuple[str, str]:
    return f"ACCOUNT#{user_ref}", "ACCOUNT"


def _correo(email_hash: str) -> tuple[str, str]:
    return f"EMAIL#{email_hash}", "EMAIL"


def _intentos(user_ref: str) -> tuple[str, str]:
    return f"ATTEMPTS#{user_ref}", "LOGIN"


class TableAccountRepository:
    def __init__(self, table: TransactionalTable) -> None:
        self._table = table

    def create(self, account: Account, event: Envelope) -> None:
        ops = [Put(account_item(account, account.version + 1), if_not_exists=True),
               *self._ocupar(account.email_hashes, account.user_ref)]
        try:
            transact_with_event(self._table, ops, TOPIC_DOMAIN, event, account.created_at)
        except TransactionCanceled:
            raise self._motivo(account.email_hashes, account.user_ref) from None

    def replace(self, before: Account, after: Account) -> None:
        cambios = {k: v for k, v in account_item(after, before.version + 1).items() if k not in _INMUTABLES}
        ocupar = after.email_hashes - before.email_hashes
        ops: list[Operation] = [Update(*_cuenta(after.user_ref), cambios, expect={"version": before.version}),
                                *self._ocupar(ocupar, after.user_ref),
                                *self._liberar(before.email_hashes - after.email_hashes, after.user_ref)]
        try:
            self._table.transact_write(ops)
        except TransactionCanceled:
            raise self._motivo(ocupar, after.user_ref) from None

    def find_by_email_hash(self, email_hash: str) -> Account | None:
        candado = self._table.get(*_correo(email_hash))
        if candado is None or candado["status"] != ACTIVE:
            return None
        return self.find_by_user_ref(candado["user_ref"])

    def find_by_user_ref(self, user_ref: str) -> Account | None:
        item = self._table.get(*_cuenta(user_ref))
        return to_account(item) if item else None

    def find_login_attempts(self, user_ref: str) -> LoginAttempts | None:
        item = self._table.get(*_intentos(user_ref))
        return to_login_attempts(item) if item else None

    def save_login_attempts(self, before: LoginAttempts, after: LoginAttempts) -> None:
        item = login_attempts_item(after, before.version + 1)
        if before.version == 0:
            op: Operation = Put(item, if_not_exists=True)
        else:
            cambios = {k: v for k, v in item.items() if k not in ("PK", "SK", "user_ref")}
            op = Update(*_intentos(after.user_ref), cambios, expect={"version": before.version})
        try:
            self._table.transact_write([op])
        except TransactionCanceled:
            raise ConcurrentUpdate("otro intento de login se cruzó con este") from None

    def _ocupar(self, hashes: frozenset[str], user_ref: str) -> list[Operation]:
        """Operaciones para ocupar los correos. Si alguno ya es de otra cuenta, falla sin escribir nada."""
        ops: list[Operation] = []
        for email_hash in sorted(hashes):
            clave = _correo(email_hash)
            candado = self._table.get(*clave)
            if candado is None:
                ops.append(Put({"PK": clave[0], "SK": clave[1], "user_ref": user_ref, "status": ACTIVE},
                               if_not_exists=True))
            elif candado["status"] == RELEASED:
                # Exigir RELEASED evita que dos cuentas se lo queden a la vez: solo una transacción lo ve libre.
                ops.append(Update(*clave, {"user_ref": user_ref, "status": ACTIVE}, expect={"status": RELEASED}))
            elif candado["user_ref"] == user_ref:  # ya es suyo: solo se comprueba que lo siga siendo
                ops.append(ConditionCheck(*clave, expect={"user_ref": user_ref, "status": ACTIVE}))
            else:
                raise EmailAlreadyRegistered("el correo ya está registrado")
        return ops

    @staticmethod
    def _liberar(hashes: frozenset[str], user_ref: str) -> list[Operation]:
        return [Update(*_correo(email_hash), {"status": RELEASED}, expect={"user_ref": user_ref, "status": ACTIVE})
                for email_hash in sorted(hashes)]

    def _motivo(self, ocupar: frozenset[str], user_ref: str) -> Exception:
        """La tabla no dice qué condición falló: se vuelven a leer los candados para saberlo.

        Si otra cuenta ocupa ahora alguno de los correos, es eso. Si no, otra escritura cambió la
        cuenta o se cruzó con esta, y repetir la petición lo resuelve.
        """
        for email_hash in ocupar:
            candado = self._table.get(*_correo(email_hash))
            if candado and candado["status"] == ACTIVE and candado["user_ref"] != user_ref:
                return EmailAlreadyRegistered("el correo ya está registrado")
        return ConcurrentUpdate("la cuenta cambió mientras se procesaba la petición; repítela")


def account_item(account: Account, version: int) -> dict[str, Any]:
    pk, sk = _cuenta(account.user_ref)
    item: dict[str, Any] = {
        "PK": pk, "SK": sk, "user_ref": account.user_ref, "role": account.role.value,
        "status": ACTIVE if account.active else DEACTIVATED, "created_at": account.created_at.isoformat(),
        "user_id": account.user_id, "email_hash": account.email_hash, "password_hash": account.password_hash,
        "email_changes": json.dumps([{"change_id": c.change_id, "email_hash": c.email_hash,
                                      "profile_version": c.profile_version} for c in account.email_changes]),
        "confirmed_profile_version": account.confirmed_profile_version,
        "session_version": account.session_version, "version": version,
    }
    if account.deactivated_at is not None:  # no se añade antes de la baja: la tabla no guarda nulos
        item["deactivated_at"] = account.deactivated_at.isoformat()
    return item


def to_account(item: dict[str, Any]) -> Account:
    return Account(
        user_ref=item["user_ref"], role=Role(item["role"]), created_at=datetime.fromisoformat(item["created_at"]),
        user_id=item["user_id"], email_hash=item["email_hash"], password_hash=item["password_hash"],
        active=item["status"] == ACTIVE,
        email_changes=tuple(EmailChange(**c) for c in json.loads(item["email_changes"])),
        confirmed_profile_version=item["confirmed_profile_version"],
        deactivated_at=datetime.fromisoformat(item["deactivated_at"]) if "deactivated_at" in item else None,
        session_version=item["session_version"], version=item["version"],
    )


def login_attempts_item(attempts: LoginAttempts, version: int) -> dict[str, Any]:
    pk, sk = _intentos(attempts.user_ref)
    # "" en vez de nulo: la tabla no guarda nulos y un Update no puede quitar atributos.
    return {"PK": pk, "SK": sk, "user_ref": attempts.user_ref, "failures": attempts.failures,
            "window_start": attempts.window_start.isoformat() if attempts.window_start else "",
            "blocked_until": attempts.blocked_until.isoformat() if attempts.blocked_until else "",
            "version": version}


def to_login_attempts(item: dict[str, Any]) -> LoginAttempts:
    def fecha(texto: str) -> datetime | None:
        return datetime.fromisoformat(texto) if texto else None
    return LoginAttempts(item["user_ref"], item["failures"], fecha(item["window_start"]),
                         fecha(item["blocked_until"]), item["version"])
