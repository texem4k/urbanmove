"""LoginEmail sobre la API de Identidad.

OJO: es una llamada síncrona entre servicios, excepción al plan §2, que solo admite
Viajes -> Reservas. Motivo: el correo no puede viajar en eventos (acaban en el lake, que es
inmutable) y el usuario debe saber al momento si está ocupado.
Si Identidad está caída no se puede cambiar el correo, pero sí el resto del perfil.
"""
from __future__ import annotations

import httpx

from services.profiles.domain.errors import (EmailUnavailable, IdentityUnavailable, InvalidProfile,
                                             NotAuthenticated, WrongPassword)
from services.profiles.domain.model import Actor
from urbanmove_shared.logging import get_correlation_id, get_logger

TIMEOUT_SEGUNDOS = 5.0  # Identidad calcula scrypt, que es lento a propósito
logger = get_logger(__name__)

_ERRORES = {
    401: (NotAuthenticated, "token no válido"),
    403: (WrongPassword, "para cambiar el correo hace falta la contraseña actual correcta"),
    409: (EmailUnavailable, "el correo ya está registrado o la cuenta acaba de cambiar"),
    422: (InvalidProfile, "el correo no es válido"),
}


class HttpLoginEmail:
    def __init__(self, client: httpx.Client) -> None:
        """`client` ya trae la URL de Identidad y el timeout."""
        self._client = client

    def change(self, actor: Actor, email: str, current_password: str | None) -> None:
        cabeceras = {"Authorization": f"Bearer {actor.access_token}"}
        if correlation_id := get_correlation_id():
            cabeceras["X-Correlation-ID"] = correlation_id
        try:
            respuesta = self._client.put("/auth/email", headers=cabeceras,
                                         json={"email": email, "current_password": current_password})
        except httpx.HTTPError as exc:
            logger.warning("Identidad no responde", extra={"error": type(exc).__name__})
            raise IdentityUnavailable("ahora no se puede cambiar el correo; inténtalo más tarde") from None
        if respuesta.status_code == 204:
            return
        if respuesta.status_code in _ERRORES:
            error, mensaje = _ERRORES[respuesta.status_code]
            raise error(mensaje)
        logger.error("respuesta inesperada de Identidad", extra={"status": respuesta.status_code})
        raise IdentityUnavailable("ahora no se puede cambiar el correo; inténtalo más tarde")
