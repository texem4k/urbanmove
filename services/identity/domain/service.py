"""Casos de uso de Identidad. Sin FastAPI, sin boto3."""
from __future__ import annotations

import re
import unicodedata
import uuid

from services.identity.domain.errors import (AccountNotFound, ConcurrentUpdate, InvalidCredentials, InvalidEmail,
                                             InvalidPassword, InvalidToken, TooManyEmailChanges, WrongPassword)
from services.identity.domain.model import Account, EmailChange, Role, Tokens
from services.identity.domain.passwords import hash_password, verify_password
from services.identity.ports import AccountRepository, TokenService
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Clock
from urbanmove_shared.pseudonym import pseudonymize, user_ref

SOURCE = "identity"
PASSWORD_MIN, PASSWORD_MAX = 10, 128
EMAIL_MAX = 254
EMAIL_CHANGES_MAX = 10  # reservas sin confirmar por cuenta; una transacción de DynamoDB admite 100 escrituras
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
            raise InvalidPassword(f"la contraseña debe tener entre {PASSWORD_MIN} y {PASSWORD_MAX} caracteres")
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
        try:
            email_hash = self._email_hash(_correo_valido(email))
        except InvalidEmail:  # ninguna cuenta puede tener ese correo
            raise InvalidCredentials("correo o contraseña incorrectos") from None
        account = self._accounts.find_by_email_hash(email_hash)
        if account and (not account.active or account.email_hash != email_hash):  # de baja, o solo reservado
            account = None
        correcta = verify_password(password, account.password_hash if account else self._hash_senuelo)
        if account is None or not correcta:
            raise InvalidCredentials("correo o contraseña incorrectos")
        return self._tokens.issue(account)

    def refresh(self, refresh_token: str) -> tuple[str, int]:
        """Solo renueva el access token: la sesión termina cuando caduca el refresh original."""
        session = self._tokens.verify_refresh(refresh_token)
        return self._tokens.issue_access(self._cuenta_activa(session.user_ref), session.auth_time)

    def reserve_email(self, access_token: str, change_id: str, email: str, current_password: str | None,
                      profile_version: int) -> None:
        """Primer paso del cambio de correo: lo reserva, pero el login sigue igual.

        El cambio se hace efectivo cuando Perfiles lo guarda, en una sola transacción con su evento
        (`activate_email`). Si algo falla antes, no se ha cambiado nada y se puede repetir.
        Una reserva que nunca se confirma ocupa el correo hasta el siguiente cambio confirmado.
        """
        account = self._cuenta_activa(self._tokens.verify_access(access_token))
        email_hash = self._email_hash(_correo_valido(email))
        # Con un token robado no basta para dejar al usuario sin acceso a su cuenta.
        if email_hash != account.email_hash and (
                current_password is None or not verify_password(current_password, account.password_hash)):
            raise WrongPassword("para cambiar el correo hace falta la contraseña actual correcta")
        if profile_version <= account.confirmed_profile_version:
            # Petición repetida o retrasada: sobre esa versión del perfil ya se guardó otro cambio.
            raise ConcurrentUpdate("el perfil cambió mientras se procesaba la petición; repítela")
        # Se reserva aunque sea el del login: puede haber otro cambio confirmado aún en camino.
        change = EmailChange(change_id, email_hash, profile_version)
        reservada = account.with_email_reserved(change)
        if len(reservada.email_changes) > EMAIL_CHANGES_MAX:
            raise TooManyEmailChanges("hay demasiados cambios de correo sin confirmar")
        self._accounts.replace(account, reservada)

    def activate_email(self, ref: str, change_id: str) -> None:
        """Segundo paso: Perfiles ya guardó el correo. Idempotente y sin importar el orden."""
        account = self._cuenta(ref)
        activada = account.with_email_activated(change_id)
        if activada != account:
            self._accounts.replace(account, activada)

    def deactivate(self, ref: str) -> None:
        """Baja lógica. Idempotente: el mismo evento puede llegar más de una vez."""
        account = self._cuenta(ref)
        if account.active:
            self._accounts.replace(account, account.deactivated(self._clock.now()))

    def _cuenta(self, ref: str) -> Account:
        account = self._accounts.find_by_user_ref(ref)
        if account is None:
            raise AccountNotFound("no existe la cuenta")
        return account

    def _cuenta_activa(self, ref: str) -> Account:
        account = self._accounts.find_by_user_ref(ref)
        if account is None or not account.active:
            raise InvalidToken("token no válido")
        return account

    def _email_hash(self, email: str) -> str:
        return pseudonymize(email, self._key, "email")


def _correo_valido(email: str) -> str:
    """Normaliza el correo y comprueba su formato. Perfiles debe normalizarlo igual.

    OJO: nadie verifica que el correo sea del usuario, ni al registrarse ni al cambiarlo;
    el plan no lo pide.
    """
    email = unicodedata.normalize("NFC", email.strip().lower())  # en este orden, repetirlo no cambia nada
    invisible = any(unicodedata.category(letra) in ("Cc", "Cf") for letra in email)
    if len(email) > EMAIL_MAX or invisible or not _PATRON_EMAIL.fullmatch(email):
        raise InvalidEmail("el correo no es válido")
    return email
