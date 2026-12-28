"""VehicleStateReader en memoria, para tests y para desarrollar sin Disponibilidad."""
from __future__ import annotations

from services.maintenance.domain.model import VehicleState
from urbanmove_shared.ports import Actor


class InMemoryVehicleState:
    """Los vehículos que no estén en `states` se dan por disponibles. None = no existe."""

    def __init__(self) -> None:
        self.states: dict[str, VehicleState | None] = {}

    def state_of(self, actor: Actor, vehicle_id: str) -> VehicleState | None:
        return self.states.get(vehicle_id, VehicleState.AVAILABLE)
