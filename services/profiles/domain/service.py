"""Casos de uso de Perfiles. Sin FastAPI, sin boto3."""
from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields
from datetime import timedelta

from services.profiles.domain.errors import (Forbidden, InvalidProfile, ProfileDeactivated, ProfileError,
                                             ProfileNotFound, RecentLoginRequired)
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
MARCAS_SEGUIDAS_MAX = 2  # tildes y otras marcas que se combinan con la letra anterior
# Logger propio con nivel fijo: la auditoría no puede desaparecer por subir LOG_LEVEL a WARNING.
auditoria = get_logger("services.profiles.audit")
auditoria.setLevel(logging.INFO)


class ProfileService:
    def __init__(self, profiles: ProfileRepository, login_email: LoginEmail, clock: Clock) -> None:
        self._profiles = profiles
        self._login_email = login_email
        self._clock = clock

    def get(self, actor: Actor, user_ref: str) -> Profile:
        _exigir_propio_o_admin(actor, user_ref)
        with _auditar(actor, user_ref, "read"):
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
        activarlo en el login. Si el guardado falla, el perfil y el login no cambian y se puede repetir;
        la reserva que queda en Identidad se descarta con el siguiente guardado del perfil.
        """
        _exigir(actor.user_ref == user_ref)
        personal = _validar(personal)
        ahora = self._clock.now()
        profile = self._profiles.find(user_ref) or Profile(user_ref, created_at=ahora, updated_at=ahora)
        _exigir_activo(profile)
        cambios = _campos_cambiados(profile.personal, personal)
        if not cambios:
            return profile
        change_id = profile.email_change_id
        if "email" in cambios:
            change_id = self._login_email.reserve(actor, personal.email, current_password, profile.version)
        # El evento dice qué campos cambiaron, nunca sus valores: acaba en el lake, que es inmutable.
        # `profile_version` (la editada) y el cambio de correo vigente le sirven a Identidad para
        # descartar las reservas que ya no pueden confirmarse.
        datos = {"user_ref": user_ref, "updated_fields": cambios, "profile_version": profile.version}
        if change_id:
            datos["email_change_id"] = change_id
        profile = profile.with_personal(personal, ahora, change_id)
        self._profiles.save(profile, new_event("UserProfileUpdated", SOURCE, datos, ahora=ahora))
        return profile

    def deactivate(self, actor: Actor, user_ref: str) -> None:
        """Baja lógica. Repetirla no falla ni emite otro evento.

        Exige haber introducido la contraseña hace poco: con un token robado no debe bastar para
        dejar a alguien sin cuenta.
        """
        _exigir_propio_o_admin(actor, user_ref)
        with _auditar(actor, user_ref, "deactivate"):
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


def _exigir_propio_o_admin(actor: Actor, user_ref: str) -> None:
    """Un admin puede sobre perfiles ajenos, pero queda escrito en el log de auditoría (`_auditar`)."""
    _exigir(actor.user_ref == user_ref or actor.role == ADMIN)


@contextmanager
def _auditar(actor: Actor, user_ref: str, accion: str) -> Iterator[None]:
    """Si un admin actúa sobre un perfil ajeno, deja una línea con el resultado: `ok` o el código del error.

    También cuentan los intentos que fallan, como leer un perfil que no existe.
    Solo seudónimos, nunca datos personales.
    """
    if actor.user_ref == user_ref:
        yield
        return
    resultado = "internal_error"
    try:
        yield
        resultado = "ok"
    except ProfileError as exc:
        resultado = exc.code
        raise
    finally:
        auditoria.info("audit", extra={"audit": True, "admin_ref": actor.user_ref, "user_ref": user_ref,
                                       "action": accion, "result": resultado})


def _exigir_activo(profile: Profile) -> None:
    if not profile.active:
        raise ProfileDeactivated("el perfil está dado de baja")


def _validar(personal: PersonalData) -> PersonalData:
    nombre = unicodedata.normalize("NFC", " ".join(personal.full_name.split()))
    # Identidad debe normalizarlo igual.
    email = unicodedata.normalize("NFC", personal.email.strip().lower())
    # Vacío o solo espacios es no tener teléfono; "---" sí es un teléfono mal escrito.
    telefono = re.sub(r"[\s-]", "", personal.phone) if personal.phone and personal.phone.strip() else None
    if not 1 <= len(nombre) <= NAME_MAX:
        raise InvalidProfile(f"el nombre debe tener entre 1 y {NAME_MAX} caracteres")
    if not any(letra.isalpha() for letra in nombre) or not _nombre_visible(nombre):
        raise InvalidProfile("el nombre no es válido")
    invisible = any(unicodedata.category(letra) in ("Cc", "Cf") for letra in email)
    if len(email) > EMAIL_MAX or invisible or not _PATRON_EMAIL.fullmatch(email):
        raise InvalidProfile("el correo no es válido")
    if telefono is not None and not _PATRON_TELEFONO.fullmatch(telefono):
        raise InvalidProfile("el teléfono no es válido")
    return PersonalData(full_name=nombre, email=email, phone=telefono)


def _nombre_visible(nombre: str) -> bool:
    """Sin caracteres de control ni invisibles de formato, y sin montones de marcas sobre una letra."""
    seguidas = 0
    for letra in nombre:
        categoria = unicodedata.category(letra)
        if categoria in ("Cc", "Cf"):
            return False
        seguidas = seguidas + 1 if categoria in ("Mn", "Me") else 0
        if seguidas > MARCAS_SEGUIDAS_MAX:
            return False
    return True


def _campos_cambiados(antes: PersonalData | None, despues: PersonalData) -> list[str]:
    return [campo.name for campo in fields(PersonalData)
            if getattr(antes, campo.name, None) != getattr(despues, campo.name)]
