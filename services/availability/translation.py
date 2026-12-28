"""Traduce los eventos de otros servicios (JSON) a tipos del dominio.

Es el único sitio que conoce los nombres de los campos de `data`. Están pendientes de acordar
con A y C: si cambian, solo se toca este fichero.

Solo se leen los campos que cada evento necesita; el resto se ignora (lector tolerante, plan §2).
"""
from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, TypeVar
from uuid import UUID

from urbanmove_shared.envelope import Envelope

from domain.events import VehicleEvent
from domain.occupancy import ZoneLimits
from domain.state_machine import MaintenanceTask, VehicleEventType
from domain.vehicle import VehicleType

ZONE_EVENTS = frozenset({"ZoneCreated", "ZoneUpdated"})

# Eventos que dejan el vehículo en una zona: necesitan `zone_id`.
_WITH_ZONE = frozenset({
    VehicleEventType.REGISTERED,
    VehicleEventType.RIDE_FINISHED,
    VehicleEventType.RETURNED,
    VehicleEventType.RELOCATION_COMPLETED,
})

VEHICLE_EVENTS = frozenset(VehicleEventType)

# "Cualquier clase Enum": permite anotar que `_enum` devuelve el mismo tipo que recibe.
EnumType = TypeVar("EnumType", bound=Enum)


class InvalidEvent(ValueError):
    """Al evento le falta un campo o trae un valor que no se entiende.

    El mensaje nombra el campo, nunca su valor: los eventos pueden llevar datos personales.
    """


def to_vehicle_event(envelope: Envelope) -> VehicleEvent:
    """El tipo de evento tiene que ser uno de VEHICLE_EVENTS."""
    data, event_type = envelope.data, VehicleEventType(envelope.event_type)
    is_registration = event_type == VehicleEventType.REGISTERED
    is_task_start = event_type == VehicleEventType.MAINTENANCE_TASK_STARTED
    return VehicleEvent(
        event_id=envelope.event_id,
        event_type=event_type,
        correlation_id=envelope.correlation_id,
        vehicle_id=_uuid(data, "vehicle_id"),
        vehicle_type=_enum(data, "vehicle_type", VehicleType) if is_registration else None,
        zone_id=_uuid(data, "zone_id") if event_type in _WITH_ZONE else None,
        task=_enum(data, "task_type", MaintenanceTask) if is_task_start else None,
    )


def to_zone_limits(envelope: Envelope) -> ZoneLimits:
    data = envelope.data
    restrictions = data.get("parking_restrictions")
    if not isinstance(restrictions, dict):
        raise InvalidEvent("'parking_restrictions' falta o no es un objeto")
    if not isinstance(data.get("active"), bool):
        raise InvalidEvent("'active' falta o no es un booleano")
    return ZoneLimits(
        zone_id=_uuid(data, "zone_id"),
        capacity=_count(data, "capacity"),
        max_per_vehicle_type=_count(restrictions, "max_per_vehicle_type"),
        active=data["active"],
    )


def _uuid(data: Mapping[str, Any], campo: str) -> UUID:
    try:
        return UUID(data[campo])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise InvalidEvent(f"'{campo}' falta o no es un UUID") from None


def _enum(data: Mapping[str, Any], campo: str, tipo: type[EnumType]) -> EnumType:
    try:
        return tipo(data.get(campo))
    except ValueError:
        validos = ", ".join(e.value for e in tipo)
        raise InvalidEvent(f"'{campo}' falta o no es uno de: {validos}") from None


def _count(data: Mapping[str, Any], campo: str) -> int:
    valor = data.get(campo)
    if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
        raise InvalidEvent(f"'{campo}' falta o no es un entero mayor o igual que 0")
    return valor
