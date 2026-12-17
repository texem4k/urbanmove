"""Casos de uso de Perfiles. Sin FastAPI, sin boto3."""
from __future__ import annotations

import re
from dataclasses import fields

from services.profiles.domain.errors import Forbidden, InvalidProfile, ProfileDeactivated, ProfileNotFound
from services.profiles.domain.model import Actor, PersonalData, Profile
from services.profiles.ports import LoginEmail, ProfileRepository
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Clock

SOURCE = "profiles"
ADMIN = "admin"
NAME_MAX, EMAIL_MAX = 100, 254
_PATRON_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
_PATRON_TELEFONO = re.compile(r"\+?[0-9]{6,15}")


class ProfileService:
    def __init__(self, profiles: ProfileRepository, login_email: LoginEmail, clock: Clock) -> None:
        self._profiles = profiles
        self._login_email = login_email
        self._clock = clock

    def get(self, actor: Actor, user_ref: str) -> Profile:
        _exigir(actor.user_ref == user_ref or actor.role == ADMIN)
        return self._activo(user_ref)

    def update(self, actor: Actor, user_ref: str, personal: PersonalData,
               current_password: str | None = None) -> Profile:
        """Solo el propio usuario. Crea el perfil si `UserRegistered` todavía no ha llegado.

        `current_password` solo hace falta si el correo no es el del login.
        """
        _exigir(actor.user_ref == user_ref)
        personal = _validar(personal)
        ahora = self._clock.now()
        profile = self._profiles.find(user_ref) or Profile(user_ref, created_at=ahora, updated_at=ahora)
        if not profile.active:
            raise ProfileDeactivated("el perfil está dado de baja")
        cambios = _campos_cambiados(profile.personal, personal)
        if "email" in cambios:
            # Primero Identidad, que sabe si el correo está libre.
            # OJO: si después falla el guardado, login y perfil quedan con correos distintos hasta
            # que se repita la petición (allí el segundo cambio no hace nada). Por eso la app de
            # usuarios debe ofrecer reintentar.
            self._login_email.change(actor, personal.email, current_password)
        if cambios:
            # El evento dice qué campos cambiaron, nunca sus valores: acaba en el lake, que es inmutable.
            evento = new_event("UserProfileUpdated", SOURCE, {"user_ref": user_ref, "updated_fields": cambios},
                               ahora=ahora)
            profile = profile.with_personal(personal, ahora)
            self._profiles.save(profile, evento)
        return profile

    def deactivate(self, actor: Actor, user_ref: str) -> None:
        """Baja del usuario. Repetirla no falla ni emite otro evento."""
        _exigir(actor.user_ref == user_ref or actor.role == ADMIN)
        profile = self._profiles.find(user_ref)
        if profile is None:
            raise ProfileNotFound("el perfil no existe")
        if profile.active:
            ahora = self._clock.now()
            evento = new_event("UserDeactivated", SOURCE, {"user_ref": user_ref}, ahora=ahora)
            self._profiles.save(profile.deactivated(ahora), evento)

    def create_empty(self, user_ref: str) -> None:
        """Alta a partir de `UserRegistered`. Si ya hay perfil, aunque sea de baja, no lo toca."""
        if self._profiles.find(user_ref) is None:
            ahora = self._clock.now()
            self._profiles.save(Profile(user_ref, created_at=ahora, updated_at=ahora))

    def _activo(self, user_ref: str) -> Profile:
        profile = self._profiles.find(user_ref)
        if profile is None:
            raise ProfileNotFound("el perfil no existe")
        if not profile.active:
            raise ProfileDeactivated("el perfil está dado de baja")
        return profile


def _exigir(permitido: bool) -> None:
    if not permitido:
        raise Forbidden("no tienes permiso sobre este perfil")


def _validar(personal: PersonalData) -> PersonalData:
    nombre = " ".join(personal.full_name.split())
    email = personal.email.strip().lower()
    telefono = re.sub(r"[\s-]", "", personal.phone or "") or None
    if not 1 <= len(nombre) <= NAME_MAX:
        raise InvalidProfile(f"el nombre debe tener entre 1 y {NAME_MAX} caracteres")
    if len(email) > EMAIL_MAX or not _PATRON_EMAIL.fullmatch(email):
        raise InvalidProfile("el correo no es válido")
    if telefono and not _PATRON_TELEFONO.fullmatch(telefono):
        raise InvalidProfile("el teléfono no es válido")
    return PersonalData(full_name=nombre, email=email, phone=telefono)


def _campos_cambiados(antes: PersonalData | None, despues: PersonalData) -> list[str]:
    return [campo.name for campo in fields(PersonalData)
            if getattr(antes, campo.name, None) != getattr(despues, campo.name)]
