"""LoginEmail sobre la API de Identidad.

OJO: es una llamada síncrona entre servicios, excepción al plan §2, que solo admite
Viajes -> Reservas. Motivo: el correo no puede viajar en eventos (acaban en el lake, que es
inmutable) y el usuario debe saber al momento si está ocupado.
Si Identidad está caída no se puede poner un correo nuevo, pero sí cambiar el resto del perfil.
"""
from __future__ import annotations

import uuid

import httpx

from services.profiles.adapters.service_token import ServiceTokenSigner
from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, IdentityUnavailable,
                                             InvalidProfile, TooManyAttempts, TooManyEmailChanges,
                                             WrongPassword)
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.ports import Actor, InvalidToken

TIMEOUT_SEGUNDOS = 5.0  # Identidad comprueba la contraseña, que es un cálculo costoso a propósito
# Cada llamada ocupa uno de los 40 hilos que atienden todas las peticiones. Con este máximo, si
# Identidad se cuelga quedan libres los demás: las llamadas que no caben fallan enseguida.
MAX_LLAMADAS = 10
ESPERA_HUECO_SEGUNDOS = 0.1
logger = get_logger(__name__)

# `code` de los errores de Identidad
_ERRORES = {
    "invalid_token": (InvalidToken, "token no válido"),
    "wrong_password": (WrongPassword, "para cambiar el correo hace falta la contraseña actual correcta"),
    "email_already_registered": (EmailUnavailable, "el correo ya está registrado"),
    "concurrent_update": (ConcurrentUpdate, "la cuenta cambió mientras se procesaba la petición; repítela"),
    "too_many_email_changes": (TooManyEmailChanges, "hay demasiados cambios de correo sin confirmar"),
    "invalid_email": (InvalidProfile, "el correo no es válido"),
}


def identity_client(url: str) -> httpx.Client:
    return httpx.Client(
        base_url=url,
        timeout=httpx.Timeout(TIMEOUT_SEGUNDOS, pool=ESPERA_HUECO_SEGUNDOS),
        limits=httpx.Limits(max_connections=MAX_LLAMADAS),
    )


class HttpLoginEmail:
    def __init__(self, client: httpx.Client, signer: ServiceTokenSigner) -> None:
        self._client = client
        self._signer = signer

    def reserve(self, actor: Actor, email: str, current_password: str | None, profile_version: int) -> str:
        cabeceras = {"Authorization": f"Bearer {actor.access_token}", "X-Service-Token": self._signer.sign()}
        if correlation_id := get_correlation_id():
            cabeceras["X-Correlation-ID"] = correlation_id
        cuerpo = {"email": email, "current_password": current_password, "profile_version": profile_version}
        try:
            respuesta = self._client.post("/auth/email-changes", headers=cabeceras, json=cuerpo)
        except httpx.HTTPError as exc:
            logger.warning("Identidad no responde", extra={"error": type(exc).__name__})
            raise IdentityUnavailable("ahora no se puede cambiar el correo; inténtalo más tarde") from None
        if respuesta.status_code == 200 and (change_id := _change_id(respuesta)):
            return change_id
        codigo = _codigo(respuesta)
        if codigo == "invalid_service_token":
            # Fallo de configuración de Perfiles, no del usuario: renovar su token no lo arreglaría.
            logger.error("Identidad rechaza el token de servicio: revisa SERVICE_TOKEN_KEY")
            raise IdentityUnavailable("ahora no se puede cambiar el correo; inténtalo más tarde")
        if codigo == "too_many_attempts":
            raise TooManyAttempts("demasiados intentos; prueba más tarde", _segundos(respuesta))
        if codigo in _ERRORES:
            error, mensaje = _ERRORES[codigo]
            raise error(mensaje)
        logger.error("respuesta inesperada de Identidad", extra={"status": respuesta.status_code, "code": codigo})
        raise IdentityUnavailable("ahora no se puede cambiar el correo; inténtalo más tarde")


def _segundos(respuesta: httpx.Response) -> int:
    """El `Retry-After` de Identidad; si no viene o no es un número, un minuto."""
    try:
        return max(1, int(respuesta.headers.get("Retry-After", "")))
    except ValueError:
        return 60


def _change_id(respuesta: httpx.Response) -> str | None:
    """Solo un UUID: el id acaba en un evento, y no debe poder colarse ahí otra cosa."""
    try:
        return str(uuid.UUID(respuesta.json()["change_id"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _codigo(respuesta: httpx.Response) -> str | None:
    try:
        return respuesta.json()["code"]
    except (ValueError, KeyError, TypeError):  # p. ej. una página de error del balanceador
        return None
