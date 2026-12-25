"""Recuento de una zona y sus límites.

El recuento se calcula a partir de los vehículos, no se guarda en un contador: así no puede
descuadrarse si un evento se repite o falla a medias.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from domain.state_machine import VehicleState
from domain.vehicle import Vehicle, VehicleType


@dataclass(frozen=True)
class ZoneLimits:
    """Copia de los límites que publica Zonas. Aquí no se recalcula el 60 %."""

    zone_id: UUID
    capacity: int
    max_per_vehicle_type: int
    active: bool = True


@dataclass(frozen=True)
class ZoneOccupancy:
    available: dict[VehicleType, int]  # se pueden reservar
    parked: dict[VehicleType, int]  # ocupan plaza

    def is_full(self, vehicle_type: VehicleType, limits: ZoneLimits) -> bool:
        """True si no cabe un vehículo más de ese tipo. Una zona dada de baja no admite ninguno."""
        return (
            not limits.active
            or sum(self.parked.values()) >= limits.capacity
            or self.parked[vehicle_type] >= limits.max_per_vehicle_type
        )


def count(zone_id: UUID, vehicles: Iterable[Vehicle]) -> ZoneOccupancy:
    """Cuenta los vehículos de la zona. Los de otras zonas se ignoran."""
    available = dict.fromkeys(VehicleType, 0)
    parked = dict.fromkeys(VehicleType, 0)
    for vehicle in vehicles:
        if vehicle.zone_id != zone_id:
            continue
        parked[vehicle.vehicle_type] += 1  # tener zona implica estar aparcado
        if vehicle.status.state is VehicleState.AVAILABLE:
            available[vehicle.vehicle_type] += 1
    return ZoneOccupancy(available, parked)
