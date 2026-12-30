"""Eventos que consume Identidad: traduce evento <-> dominio.

El bucle (leer, confirmar, reintentar) es el de `shared/urbanmove_shared/consumer_loop.py`: aquí solo
se decide qué hace cada evento. Todo es idempotente, porque un evento puede llegar dos veces.
"""
from __future__ import annotations

from services.identity.domain.service import IdentityService
from urbanmove_shared.consumer_loop import Handler
from urbanmove_shared.envelope import Envelope, EnvelopeError


def handle(event: Envelope, service: IdentityService) -> None:
    if event.event_type == "UserDeactivated":
        service.deactivate(_texto(event, "user_ref"))
    elif event.event_type == "UserProfileUpdated" and "email_change_id" in event.data:
        service.activate_email(_texto(event, "user_ref"), _texto(event, "email_change_id"))


def _texto(event: Envelope, campo: str) -> str:
    valor = event.data.get(campo)
    if not isinstance(valor, str) or not valor:
        raise EnvelopeError(f"'{campo}' falta o no es un texto no vacío")
    return valor


def handler(service: IdentityService) -> Handler:
    """Lo que necesitan `process_batch` y `ConsumerWorker` de `shared`."""
    return lambda event: handle(event, service)
