"""Eventos que consume Identidad: traduce evento <-> dominio.

El bucle (leer, confirmar, reintentar) es el de `shared/urbanmove_shared/consumer_loop.py`: aquí solo
se decide qué hace cada evento. Todo es idempotente, porque un evento puede llegar dos veces.
"""
from __future__ import annotations

from services.identity.domain.service import IdentityService
from urbanmove_shared.consumer_loop import Handler
from urbanmove_shared.envelope import Envelope, EnvelopeError
from urbanmove_shared.logging import get_logger

ORIGEN = "profiles"  # los dos eventos que consume Identidad solo los puede emitir Perfiles
logger = get_logger(__name__)


def handle(event: Envelope, service: IdentityService) -> None:
    if event.event_type not in ("UserDeactivated", "UserProfileUpdated"):
        return
    if event.source != ORIGEN:
        # Se confirma sin aplicarlo: reintentarlo no cambiaría nada.
        logger.warning("evento de un origen no esperado: se ignora",
                       extra={"event_id": event.event_id, "event_type": event.event_type, "source": event.source})
        return
    if event.event_type == "UserDeactivated":
        service.deactivate(_texto(event, "user_ref"))
    elif event.event_type == "UserProfileUpdated":
        change_id = _texto(event, "email_change_id") if "email_change_id" in event.data else None
        service.apply_profile_saved(_texto(event, "user_ref"), _version(event), change_id)


def _version(event: Envelope) -> int:
    valor = event.data.get("profile_version")
    if type(valor) is not int or valor < 0:  # `type`: un booleano también es un int
        raise EnvelopeError("'profile_version' falta o no es un entero no negativo")
    return valor


def _texto(event: Envelope, campo: str) -> str:
    valor = event.data.get(campo)
    if not isinstance(valor, str) or not valor:
        raise EnvelopeError(f"'{campo}' falta o no es un texto no vacío")
    return valor


def handler(service: IdentityService) -> Handler:
    """Lo que necesitan `process_batch` y `ConsumerWorker` de `shared`."""
    return lambda event: handle(event, service)
