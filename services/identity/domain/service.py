"""Casos de uso de Identidad. Sin FastAPI, sin boto3."""
from __future__ import annotations

import re
import uuid

from services.identity.domain.errors import (AccountNotFound, InvalidCredentials, InvalidRegistration,
                                             InvalidToken, WrongPassword)
from services.identity.domain.model import Account, Role, Tokens
from services.identity.domain.passwords import hash_password, verify_password
from services.identity.ports import AccountRepository, TokenService
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Clock
from urbanmove_shared.pseudonym import pseudonymize, user_ref

SOURCE = "identity"
PASSWORD_MIN, PASSWORD_MAX = 10, 128
EMAIL_MAX = 254
_PATRON_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")


class IdentityService:
    def __init__(self, accounts: AccountRepository, tokens: TokenService, clock: Clock, pseudonym_key: str) -> None:
        self._accounts = accounts
        self._tokens = tokens
        self._clock = clock
        self._key = pseudonym_key
        # Se comprueba cuando el correo no existe, para que el login tarde lo mismo en ambos casos.
        self._hash_senuelo = hash_password(uuid.uuid4().hex)

    def register(self, email: str, password: str, role: Role = Role.USER) -> Account:
        """`role` es para las semillas: la API pública solo crea usuarios `user`."""
        email = _correo_valido(email)
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            raise InvalidRegistration(f"la contraseña debe tener entre {PASSWORD_MIN} y {PASSWORD_MAX} caracteres")
        ahora = self._clock.now()
        user_id = str(uuid.uuid4())
        account = Account(
            user_ref=user_ref(user_id, self._key),
            role=role,
            created_at=ahora,
            user_id=user_id,
            email_hash=self._email_hash(email),
            password_hash=hash_password(password),
        )
        evento = new_event("UserRegistered", SOURCE, {"user_ref": account.user_ref, "role": role.value}, ahora=ahora)
        self._accounts.create(account, evento)
        return account

    def login(self, email: str, password: str) -> Tokens:
        account = self._accounts.find_by_email_hash(self._email_hash(_normalizar(email)))
        guardado = account.password_hash if account and account.password_hash else self._hash_senuelo
        correcta = verify_password(password, guardado)
        if account is None or not account.active or not correcta:
            raise InvalidCredentials("correo o contraseña incorrectos")
        return self._tokens.issue(account)

    def refresh(self, refresh_token: str) -> tuple[str, int]:
        """Solo renueva el access token: la sesión termina cuando caduca el refresh original."""
        account = self._accounts.find_by_user_ref(self._tokens.verify_refresh(refresh_token))
        if account is None or not account.active:
            raise InvalidToken("token no válido")
        return self._tokens.issue_access(account)

    def change_email(self, access_token: str, email: str, current_password: str | None) -> None:
        """Cambia el correo del login. Si ya es ese, no hace nada ni pide contraseña:
        así Perfiles puede repetir la petición si se quedó a medias."""
        account = self._accounts.find_by_user_ref(self._tokens.verify_access(access_token))
        if account is None or not account.active:
            raise InvalidToken("token no válido")
        nuevo = self._email_hash(_correo_valido(email))
        if nuevo == account.email_hash:
            return
        # Con un token robado no basta para dejar al usuario sin acceso a su cuenta.
        if current_password is None or not verify_password(current_password, account.password_hash):
            raise WrongPassword("para cambiar el correo hace falta la contraseña actual correcta")
        self._accounts.change_email(account, nuevo)

    def deactivate(self, ref: str) -> None:
        """Idempotente: el mismo evento puede llegar más de una vez."""
        account = self._accounts.find_by_user_ref(ref)
        if account is None:
            raise AccountNotFound("no existe la cuenta que se quiere dar de baja")
        if account.active:
            self._accounts.save_deactivated(account.deactivated())

    def _email_hash(self, email: str) -> str:
        return pseudonymize(email, self._key, "email")


def _correo_valido(email: str) -> str:
    """OJO: solo comprueba el formato. Nadie verifica que el correo sea del usuario, ni al
    registrarse ni al cambiarlo; el plan no lo pide."""
    email = _normalizar(email)
    if len(email) > EMAIL_MAX or not _PATRON_EMAIL.fullmatch(email):
        raise InvalidRegistration("el correo no es válido")
    return email


def _normalizar(email: str) -> str:
    return email.strip().lower()
