"""Casos de uso de Perfiles. Sin FastAPI, sin boto3."""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import fields
from datetime import timedelta

from services.profiles.domain.errors import (Forbidden, InvalidProfile, ProfileDeactivated, ProfileNotFound,
                                             RecentLoginRequired)
from services.profiles.domain.model import PersonalData, Profile
from services.profiles.ports import LoginEmail, ProfileRepository
from urbanmove_shared.envelope import new_event
from urbanmove_shared.logging import get_logger
from urbanmove_shared.ports import Actor, Clock

SOURCE = "profiles"
ADMIN = "admin"
NAME_MAX, EMAIL_MAX = 100, 254
LOGIN_RECIENTE = timedelta(minutes=5)
_PATRON_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
_PATRON_TELEFONO = re.compile(r"\+?[0-9]{6,15}")
logger = get_logger(__name__)


class ProfileService:
    def __init__(self, profiles: ProfileRepository, login_email: LoginEmail, clock: Clock) -> None:
        self._profiles = profiles
        self._login_email = login_email
        self._clock = clock

    def get(self, actor: Actor, user_ref: str) -> Profile:
        _exigir_propio_o_admin(actor, user_ref, "read")
        profile = self._profiles.find(user_ref)
        if profile is None:
            raise ProfileNotFound("el perfil no existe")
        _exigir_activo(profile)
        return profile

    def update(self, actor: Actor, user_ref: str, personal: PersonalData,
               current_password: str | None = None) -> Profile:
        """Solo el propio usuario. Crea el perfil si `UserRegistered` todavía no ha llegado.

        `current_password` solo hace falta si el correo no es el del login.

        Un correo nuevo se reserva primero en Identidad, que sabe si está libre. El cambio se hace
        efectivo al guardar el perfil, en una sola transacción con el evento que hace a Identidad
        activarlo en el login. Si algo falla antes, no ha cambiado nada y se puede repetir.
        """
        _exigir(actor.user_ref == user_ref)
        personal = _validar(personal)
        ahora = self._clock.now()
        profile = self._profiles.find(user_ref) or Profile(user_ref, created_at=ahora, updated_at=ahora)
        _exigir_activo(profile)
        cambios = _campos_cambiados(profile.personal, personal)
        if not cambios:
            return profile
        # El evento dice qué campos cambiaron, nunca sus valores: acaba en el lake, que es inmutable.
        datos = {"user_ref": user_ref, "updated_fields": cambios}
        if "email" in cambios:
            change_id = str(uuid.uuid4())
            self._login_email.reserve(actor, change_id, personal.email, current_password, profile.version)
            datos["email_change_id"] = change_id
        profile = profile.with_personal(personal, ahora)
        self._profiles.save(profile, new_event("UserProfileUpdated", SOURCE, datos, ahora=ahora))
        return profile

    def deactivate(self, actor: Actor, user_ref: str) -> None:
        """Baja lógica. Repetirla no falla ni emite otro evento.

        Exige haber introducido la contraseña hace poco: con un token robado no debe bastar para
        dejar a alguien sin cuenta.
        """
        _exigir_propio_o_admin(actor, user_ref, "deactivate")
        ahora = self._clock.now()
        if ahora - actor.auth_time > LOGIN_RECIENTE:
            raise RecentLoginRequired("vuelve a iniciar sesión para darte de baja")
        # El token del propio usuario demuestra que su cuenta existe, aunque `UserRegistered` no haya
        # llegado. Un admin podría haberse equivocado de identificador.
        if actor.user_ref != user_ref and self._profiles.find(user_ref) is None:
            raise ProfileNotFound("el perfil no existe")
        self._profiles.deactivate(user_ref, ahora, new_event("UserDeactivated", SOURCE, {"user_ref": user_ref},
                                                             ahora=ahora))

    def create_empty(self, user_ref: str) -> None:
        """Alta a partir de `UserRegistered`. Si ya hay perfil, aunque sea de baja, no lo toca."""
        if self._profiles.find(user_ref) is None:
            ahora = self._clock.now()
            self._profiles.save(Profile(user_ref, created_at=ahora, updated_at=ahora))


def _exigir(permitido: bool) -> None:
    if not permitido:
        raise Forbidden("no tienes permiso sobre este perfil")


def _exigir_propio_o_admin(actor: Actor, user_ref: str, accion: str) -> None:
    """Un admin puede sobre perfiles ajenos, pero queda escrito en el log de auditoría.

    Se anota al conceder el permiso, antes de saber si el perfil existe: también cuenta el intento.
    Solo seudónimos, nunca datos personales.
    """
    _exigir(actor.user_ref == user_ref or actor.role == ADMIN)
    if actor.user_ref != user_ref:
        logger.info("audit", extra={"audit": True, "admin_ref": actor.user_ref, "user_ref": user_ref,
                                    "action": accion})


def _exigir_activo(profile: Profile) -> None:
    if not profile.active:
        raise ProfileDeactivated("el perfil está dado de baja")


def _validar(personal: PersonalData) -> PersonalData:
    nombre = unicodedata.normalize("NFC", " ".join(personal.full_name.split()))
    # Identidad debe normalizarlo igual.
    email = unicodedata.normalize("NFC", personal.email.strip().lower())
    telefono = re.sub(r"[\s-]", "", personal.phone) if personal.phone else None
    if not 1 <= len(nombre) <= NAME_MAX:
        raise InvalidProfile(f"el nombre debe tener entre 1 y {NAME_MAX} caracteres")
    if not any(letra.isalpha() for letra in nombre) or any(unicodedata.category(letra) == "Cc" for letra in nombre):
        raise InvalidProfile("el nombre no es válido")
    invisible = any(unicodedata.category(letra) in ("Cc", "Cf") for letra in email)
    if len(email) > EMAIL_MAX or invisible or not _PATRON_EMAIL.fullmatch(email):
        raise InvalidProfile("el correo no es válido")
    if telefono is not None and not _PATRON_TELEFONO.fullmatch(telefono):
        raise InvalidProfile("el teléfono no es válido")
    return PersonalData(full_name=nombre, email=email, phone=telefono)


def _campos_cambiados(antes: PersonalData | None, despues: PersonalData) -> list[str]:
    return [campo.name for campo in fields(PersonalData)
            if getattr(antes, campo.name, None) != getattr(despues, campo.name)]
