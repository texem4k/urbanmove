"""VehicleStatusReader en memoria, para tests y para desarrollar sin Disponibilidad."""
from __future__ import annotations

from services.maintenance.domain.model import VehicleStatus
from urbanmove_shared.ports import Actor


class InMemoryVehicleStatus:
    """Los vehículos que no estén en `states` se dan por disponibles. None = no existe."""

    def __init__(self) -> None:
        self.states: dict[str, VehicleStatus | None] = {}

    def status_of(self, actor: Actor, vehicle_id: str) -> VehicleStatus | None:
        return self.states.get(vehicle_id, VehicleStatus.AVAILABLE)
