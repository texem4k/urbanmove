"""Casos de uso de Identidad. Sin FastAPI, sin boto3."""
from __future__ import annotations

import math
import re
import unicodedata
import uuid
from datetime import timedelta

from services.identity.domain.errors import (AccountNotFound, ConcurrentUpdate, InvalidCredentials, InvalidEmail,
                                             InvalidPassword, InvalidToken, TooManyAttempts, TooManyEmailChanges,
                                             WrongPassword)
from services.identity.domain.model import Account, LoginAttempts, Role, Tokens
from services.identity.domain.passwords import hash_password, verify_password
from services.identity.ports import AccountRepository, TokenService
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import get_logger
from urbanmove_shared.ports import Clock
from urbanmove_shared.pseudonym import pseudonymize, user_ref

SOURCE = "identity"
PASSWORD_MIN, PASSWORD_MAX = 10, 128
EMAIL_MAX = 254
EMAIL_CHANGES_MAX = 10  # reservas sin confirmar por cuenta; una transacción de DynamoDB admite 100 escrituras
# Intentos de login. OJO: quien conozca un correo puede bloquear esa cuenta 15 minutos a propósito.
MAX_INTENTOS = 5
VENTANA_INTENTOS = BLOQUEO = timedelta(minutes=15)
ESCRITURAS_INTENTO = 3  # si otro intento escribe a la vez, se vuelve a leer
_PATRON_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
logger = get_logger(__name__)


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
        if account is None:
            # Se calcula igual, para que no se note por el tiempo si el correo existe.
            verify_password(password, self._hash_senuelo)
            raise InvalidCredentials("correo o contraseña incorrectos")
        if not self._contraseña_correcta(account, password):
            raise InvalidCredentials("correo o contraseña incorrectos")
        return self._tokens.issue(account)

    def refresh(self, refresh_token: str) -> tuple[str, int]:
        """Solo renueva el access token: la sesión termina cuando caduca el refresh original."""
        session = self._tokens.verify_refresh(refresh_token)
        account = self._cuenta_activa(session.user_ref)
        if session.session_version != account.session_version:  # sesiones cerradas después de este login
            raise InvalidToken("token no válido")
        return self._tokens.issue_access(account, session.auth_time)

    def revoke_sessions(self, access_token: str) -> None:
        """Cierra todas las sesiones de la cuenta: ningún refresh token anterior sirve ya.

        OJO: los access tokens ya emitidos siguen valiendo hasta que caducan (15 minutos), porque los
        demás servicios los comprueban sin preguntar a Identidad.
        """
        account = self._cuenta_activa(self._tokens.verify_access(access_token))
        self._accounts.replace(account, account.with_sessions_revoked())

    def reserve_email(self, access_token: str, email: str, current_password: str | None,
                      profile_version: int) -> str:
        """Primer paso del cambio de correo: lo reserva, pero el login sigue igual. Devuelve el id del cambio.

        El cambio se hace efectivo cuando Perfiles guarda el perfil, en una sola transacción con su evento
        (`apply_profile_saved`). Si Perfiles no llega a guardarlo, el login no cambia y la reserva se
        descarta con el siguiente guardado del perfil, sea del campo que sea.
        """
        account = self._cuenta_activa(self._tokens.verify_access(access_token))
        email_hash = self._email_hash(_correo_valido(email))
        # Con un token robado no basta para dejar al usuario sin acceso a su cuenta.
        if email_hash != account.email_hash and (
                current_password is None or not self._contraseña_correcta(account, current_password)):
            raise WrongPassword("para cambiar el correo hace falta la contraseña actual correcta")
        if profile_version <= account.profile_version_seen:
            # Petición repetida o retrasada: esa versión del perfil ya se guardó.
            raise ConcurrentUpdate("el perfil cambió mientras se procesaba la petición; repítela")
        # Se reserva aunque sea el del login: puede haber otro cambio confirmado aún en camino.
        reservada, change_id = account.with_email_reserved(email_hash, profile_version, str(uuid.uuid4()))
        if len(reservada.email_changes) > EMAIL_CHANGES_MAX:
            raise TooManyEmailChanges("hay demasiados cambios de correo sin confirmar")
        if reservada != account:
            self._accounts.replace(account, reservada)
        return change_id

    def apply_profile_saved(self, ref: str, profile_version: int, change_id: str | None) -> None:
        """Segundo paso: Perfiles guardó el perfil, y `change_id` es el de su correo. Idempotente y sin
        importar el orden."""
        account = self._cuenta(ref)
        guardada = account.with_profile_saved(profile_version, change_id)
        if guardada != account:
            self._accounts.replace(account, guardada)

    def deactivate(self, ref: str) -> None:
        """Baja lógica. Idempotente: el mismo evento puede llegar más de una vez."""
        account = self._cuenta(ref)
        if account.active:
            self._accounts.replace(account, account.deactivated(self._clock.now()))

    def _contraseña_correcta(self, account: Account, password: str) -> bool:
        """Toda comprobación de la contraseña pasa por aquí, para que cuente en el límite de intentos.

        Con un token robado, el cambio de correo serviría si no para probar contraseñas sin límite.
        Lanza TooManyAttempts si la cuenta está bloqueada.
        """
        # Antes de calcular el hash: una cuenta bloqueada tampoco gasta CPU.
        self._anotar_intento(account.user_ref)
        if not verify_password(password, account.password_hash):
            return False
        self._olvidar_intentos(account.user_ref)
        return True

    def _anotar_intento(self, ref: str) -> None:
        """Lanza TooManyAttempts si la cuenta está bloqueada o este intento supera el límite."""
        for _ in range(ESCRITURAS_INTENTO):
            ahora = self._clock.now()
            antes = self._accounts.find_login_attempts(ref) or LoginAttempts(ref)
            if antes.blocked(ahora):
                raise TooManyAttempts("demasiados intentos; prueba más tarde", _segundos(antes.blocked_until - ahora))
            despues = antes.with_attempt(ahora, VENTANA_INTENTOS)
            bloquear = despues.failures > MAX_INTENTOS
            if bloquear:
                despues = antes.with_block(ahora, BLOQUEO)
            try:
                self._accounts.save_login_attempts(antes, despues)
            except ConcurrentUpdate:
                continue
            if bloquear:
                raise TooManyAttempts("demasiados intentos; prueba más tarde", _segundos(BLOQUEO))
            return
        # Sin poder anotarlo no se comprueba la contraseña: si no, muchos intentos a la vez saltarían el límite.
        raise TooManyAttempts("hay otros intentos en curso; repítelo", 1)

    def _olvidar_intentos(self, ref: str) -> None:
        for _ in range(ESCRITURAS_INTENTO):
            antes = self._accounts.find_login_attempts(ref)
            if antes is None or antes == antes.cleared():
                return
            try:
                self._accounts.save_login_attempts(antes, antes.cleared())
                return
            except ConcurrentUpdate:
                continue
        # Si no se pudo, queda algún intento contado de más: como mucho adelanta un bloqueo.
        logger.warning("no se pudieron poner a cero los intentos de login", extra={"user_ref": ref})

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


def _segundos(duracion: timedelta) -> int:
    return max(1, math.ceil(duracion.total_seconds()))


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
