"""Errores de negocio de Perfiles. Sus mensajes nunca incluyen datos personales.

`code` es parte del contrato de la API: los clientes deciden con él, no con el texto.
"""
from __future__ import annotations


class ProfileError(Exception):
    """Base de los errores esperables."""
    code = "profile_error"


class InvalidProfile(ProfileError):
    code = "invalid_profile"


class ProfileNotFound(ProfileError):
    code = "profile_not_found"


class ProfileDeactivated(ProfileError):
    """El usuario se dio de baja: el perfil no se puede leer ni volver a rellenar."""
    code = "profile_deactivated"


class ConcurrentUpdate(ProfileError):
    """Otra petición cambió los datos a la vez. El perfil no ha cambiado: se puede repetir."""
    code = "concurrent_update"


class EmailUnavailable(ProfileError):
    """El correo es de otra cuenta: repetir la petición no sirve."""
    code = "email_unavailable"


class WrongPassword(ProfileError):
    code = "wrong_password"


class IdentityUnavailable(ProfileError):
    """Identidad no responde. El perfil no ha cambiado: se puede repetir más tarde."""
    code = "identity_unavailable"


class TooManyEmailChanges(ProfileError):
    """Hay demasiados cambios de correo sin confirmar en Identidad."""
    code = "too_many_email_changes"


class TooManyAttempts(ProfileError):
    """Identidad bloqueó la cuenta por demasiados intentos con contraseña errónea."""
    code = "too_many_attempts"

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after  # segundos


class RecentLoginRequired(ProfileError):
    """Hay que volver a introducir la contraseña: renovar el token no basta."""
    code = "recent_login_required"


class Forbidden(ProfileError):
    code = "forbidden"
