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
        # x = longitud, y = latitud (grados); radio en metros. En el evento van como
        # números JSON; el adaptador de DynamoDB tendrá que usar Decimal.
        "operating_area": {
            "x": zone.operating_area.x,
            "y": zone.operating_area.y,
            "radius_m": zone.operating_area.radius_m,
        },
        # Ya calculado (60 % de la capacidad, hacia arriba) para que nadie repita la cuenta.
        "parking_restrictions": {
            "max_per_vehicle_type": zone.parking_restrictions.max_per_vehicle_type,
        },
    }


def zone_created(zone: Zone) -> Envelope:
    return new_event(ZONE_CREATED, SOURCE, zone_data(zone))


def zone_updated(zone: Zone) -> Envelope:
    return new_event(ZONE_UPDATED, SOURCE, zone_data(zone))
