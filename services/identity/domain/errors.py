"""Errores de negocio de Identidad. Sus mensajes nunca incluyen correos, contraseñas ni tokens."""
from __future__ import annotations


class IdentityError(Exception):
    """Base de los errores esperables."""


class InvalidRegistration(IdentityError):
    """El correo o la contraseña no cumplen los requisitos."""


class EmailAlreadyRegistered(IdentityError):
    pass


class InvalidCredentials(IdentityError):
    """No distingue entre correo desconocido, contraseña errónea y cuenta de baja."""


class WrongPassword(IdentityError):
    """La contraseña actual falta o no es correcta al cambiar un dato sensible."""


class ConcurrentUpdate(IdentityError):
    """La cuenta cambió entre la lectura y la escritura."""


class InvalidToken(IdentityError):
    pass


class AccountNotFound(IdentityError):
    pass
