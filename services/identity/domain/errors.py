"""Errores de negocio de Identidad. Sus mensajes nunca incluyen correos, contraseñas ni tokens.

`code` es parte del contrato de la API: los clientes deciden con él, no con el texto.
"""
from __future__ import annotations


class IdentityError(Exception):
    """Base de los errores esperables."""
    code = "identity_error"


class InvalidEmail(IdentityError):
    code = "invalid_email"


class InvalidPassword(IdentityError):
    """La contraseña elegida no cumple los requisitos."""
    code = "invalid_password"


class EmailAlreadyRegistered(IdentityError):
    """El correo es el de otra cuenta, o esta lo tiene reservado."""
    code = "email_already_registered"


class InvalidCredentials(IdentityError):
    """No distingue entre correo desconocido, contraseña errónea y cuenta de baja."""
    code = "invalid_credentials"


class WrongPassword(IdentityError):
    """La contraseña actual falta o no es correcta al cambiar un dato sensible."""
    code = "wrong_password"


class ConcurrentUpdate(IdentityError):
    """La cuenta cambió entre la lectura y la escritura. No se ha aplicado nada: se puede repetir."""
    code = "concurrent_update"


class TooManyEmailChanges(IdentityError):
    """Demasiadas reservas de correo sin confirmar."""
    code = "too_many_email_changes"


class TooManyAttempts(IdentityError):
    """Demasiados intentos de login: la cuenta queda bloqueada un rato."""
    code = "too_many_attempts"

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after  # segundos


class InvalidToken(IdentityError):
    code = "invalid_token"


class InvalidServiceToken(IdentityError):
    """El token con el que Perfiles se identifica no vale: es un fallo de configuración, no del usuario."""
    code = "invalid_service_token"


class AccountNotFound(IdentityError):
    code = "account_not_found"
