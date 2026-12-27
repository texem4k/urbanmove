"""API HTTP del servicio de Disponibilidad (FastAPI).

Solo consultas: el estado de los vehículos cambia únicamente por eventos, nunca por HTTP.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from urbanmove_shared.logging import new_correlation_id, set_correlation_id
from urbanmove_shared.ports import EventPublisher

from domain.occupancy import ZoneOccupancy
from domain.state_machine import VehicleState
from domain.vehicle import Vehicle, VehicleType
from ports import AvailabilityRepository
from use_cases import AvailabilityUseCases, VehicleNotFound, ZoneNotFound, ZoneParking

CORRELATION_HEADER = "X-Correlation-Id"


class ZoneAvailabilityOut(BaseModel):
    zone_id: UUID
    available: dict[VehicleType, int]

    @classmethod
    def from_occupancy(cls, zone_id: UUID, occupancy: ZoneOccupancy) -> "ZoneAvailabilityOut":
        return cls(zone_id=zone_id, available=occupancy.available)


class ZoneParkingOut(BaseModel):
    zone_id: UUID
    capacity: int
    max_per_vehicle_type: int
    parked: dict[VehicleType, int]
    full: dict[VehicleType, bool]

    @classmethod
    def from_parking(cls, parking: ZoneParking) -> "ZoneParkingOut":
        limits, occupancy = parking.limits, parking.occupancy
        return cls(
            zone_id=limits.zone_id,
            capacity=limits.capacity,
            max_per_vehicle_type=limits.max_per_vehicle_type,
            parked=occupancy.parked,
            full={tipo: occupancy.is_full(tipo, limits) for tipo in VehicleType},
        )


class VehicleOut(BaseModel):
    id: UUID
    vehicle_type: VehicleType
    state: VehicleState
    zone_id: UUID | None

    @classmethod
    def from_vehicle(cls, vehicle: Vehicle) -> "VehicleOut":
        return cls(id=vehicle.id, vehicle_type=vehicle.vehicle_type,
                   state=vehicle.status.state, zone_id=vehicle.zone_id)


def _canonical_uuid(valor: str | None) -> str | None:
    """UUID en forma canónica (minúsculas) o None si no es un UUID válido."""
    if not valor:
        return None
    try:
        return str(UUID(valor))
    except ValueError:
        return None


def create_app(repository: AvailabilityRepository, publisher: EventPublisher, lifespan=None) -> FastAPI:
    """`lifespan` es lo que hay que hacer al arrancar y al parar; lo pone main.py."""
    # TODO autenticación: JWT y roles cuando A/C tengan la validación.
    app = FastAPI(title="UrbanMove - Disponibilidad", lifespan=lifespan)
    use_cases = AvailabilityUseCases(repository, publisher)

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        # El Envelope exige un UUID canónico: si la cabecera no lo es, se genera uno nuevo.
        correlation_id = _canonical_uuid(request.headers.get(CORRELATION_HEADER)) or new_correlation_id()
        set_correlation_id(correlation_id)
        response = await call_next(request)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response

    @app.exception_handler(ZoneNotFound)
    @app.exception_handler(VehicleNotFound)
    async def _not_found(request: Request, exc: LookupError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/availability/zones/{zone_id}", response_model=ZoneAvailabilityOut)
    def search_zone(zone_id: UUID, background: BackgroundTasks) -> ZoneAvailabilityOut:
        """Buscar vehículo en una zona. Cada llamada cuenta como demanda: para saber si cabe un
        vehículo hay que usar `/parking`."""
        occupancy = use_cases.get_parking(zone_id).occupancy
        background.add_task(use_cases.record_search, zone_id, occupancy)  # se ejecuta tras responder
        return ZoneAvailabilityOut.from_occupancy(zone_id, occupancy)

    @app.get("/availability/zones/{zone_id}/parking", response_model=ZoneParkingOut)
    def get_parking(zone_id: UUID) -> ZoneParkingOut:
        """Consultar si cabe un vehículo en la zona. No cuenta como demanda."""
        return ZoneParkingOut.from_parking(use_cases.get_parking(zone_id))

    @app.get("/availability/vehicles/{vehicle_id}", response_model=VehicleOut)
    def get_vehicle(vehicle_id: UUID) -> VehicleOut:
        return VehicleOut.from_vehicle(use_cases.get_vehicle(vehicle_id))

    return app
