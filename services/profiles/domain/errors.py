"""Errores de negocio de Perfiles. Sus mensajes nunca incluyen datos personales."""
from __future__ import annotations


class ProfileError(Exception):
    """Base de los errores esperables."""


class InvalidProfile(ProfileError):
    pass


class ProfileNotFound(ProfileError):
    pass


class ProfileDeactivated(ProfileError):
    """El usuario se dio de baja: el perfil no se puede leer ni volver a rellenar."""


class ConcurrentUpdate(ProfileError):
    """Otra petición cambió el perfil entre la lectura y la escritura."""


class EmailUnavailable(ProfileError):
    pass


class WrongPassword(ProfileError):
    pass


class IdentityUnavailable(ProfileError):
    """Identidad no responde: no se puede cambiar el correo, pero sí el resto del perfil."""


class NotAuthenticated(ProfileError):
    pass


class Forbidden(ProfileError):
    pass
