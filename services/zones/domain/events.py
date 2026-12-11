"""Eventos que emite el servicio de Zonas.

Traduce una `Zone` al `data` del evento. Es el contrato con los consumidores
(Viajes mantiene una proyección local de zonas), así que cualquier cambio aquí
hay que acordarlo con quien los consume.
"""
from __future__ import annotations

from typing import Any

from urbanmove_shared.envelope import Envelope, new_event

from domain.zone import Zone

SOURCE = "zones"
ZONE_CREATED = "ZoneCreated"
ZONE_UPDATED = "ZoneUpdated"


def zone_data(zone: Zone) -> dict[str, Any]:
    """Zona completa, solo con tipos JSON. Provisional: revisar con A (Viajes)."""
    return {
        "zone_id": str(zone.id),
        "name": zone.name,
        "capacity": zone.capacity,
        "active": zone.active,
        # TODO "parking_restrictions": {"allowed_vehicle_types": [...]}, con la lista
        #   ordenada para que el JSON sea estable. Si la capacidad pasa a ser por tipo,
        #   iría aquí dentro y "capacity" desaparecería del nivel superior.
        # TODO "operating_area": {"lat": ..., "lon": ..., "radius_m": ...}. En el evento
        #   van como números JSON; el adaptador de DynamoDB tendrá que usar Decimal.
    }


def zone_created(zone: Zone) -> Envelope:
    return new_event(ZONE_CREATED, SOURCE, zone_data(zone))


def zone_updated(zone: Zone) -> Envelope:
    return new_event(ZONE_UPDATED, SOURCE, zone_data(zone))
