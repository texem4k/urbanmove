"""API HTTP del servicio de Zonas (FastAPI).

Solo traduce HTTP <-> dominio: las reglas de negocio viven en `Zone` y `ZoneUseCases`.
El repositorio se inyecta desde fuera (`create_app`), así la API no conoce el adaptador.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from urbanmove_shared.logging import new_correlation_id, set_correlation_id

from domain.zone import (
    CapacityBelowOccupancy,
    InvalidZone,
    OperatingArea,
    Zone,
    ZoneInactive,
    ZoneNotFound,
)
from ports import ConcurrentUpdate, OccupancyUnavailable, ParkingOccupancy, ZoneRepository
from use_cases import ZoneUseCases

CORRELATION_HEADER = "X-Correlation-Id"

# Modo estricto: "10", 1.5 o true no se convierten en silencio a int; 123 no pasa a str.
# extra="forbid": un campo desconocido es un error (422), no se ignora.
_ENTRADA = ConfigDict(strict=True, extra="forbid")


class OperatingAreaIn(BaseModel):
    """x = longitud, y = latitud (grados); radio en metros. Los rangos los valida el dominio."""

    model_config = _ENTRADA
    x: float
    y: float
    radius_m: float


class ZoneIn(BaseModel):
    model_config = _ENTRADA
    name: str
    capacity: int
    operating_area: OperatingAreaIn


class ZonePatch(BaseModel):
    """Campo ausente o null = no cambiar (semántica de `update_zone`).

    Sin operating_area: el área no se puede cambiar, y por extra="forbid" enviarla da 422.
    """

    model_config = _ENTRADA
    name: str | None = None
    capacity: int | None = None


class OperatingAreaOut(BaseModel):
    x: float
    y: float
    radius_m: float


class ParkingRestrictionsOut(BaseModel):
    max_per_vehicle_type: int


class ZoneOut(BaseModel):
    id: str
    name: str
    capacity: int
    active: bool
    operating_area: OperatingAreaOut
    parking_restrictions: ParkingRestrictionsOut

    @classmethod
    def from_zone(cls, zone: Zone) -> "ZoneOut":
        area = zone.operating_area
        return cls(
            id=str(zone.id), name=zone.name, capacity=zone.capacity, active=zone.active,
            operating_area=OperatingAreaOut(x=area.x, y=area.y, radius_m=area.radius_m),
            parking_restrictions=ParkingRestrictionsOut(
                max_per_vehicle_type=zone.parking_restrictions.max_per_vehicle_type),
        )


def _canonical_uuid(valor: str | None) -> str | None:
    """UUID en forma canónica (minúsculas) o None si no es un UUID válido."""
    if not valor:
        return None
    try:
        return str(UUID(valor))
    except ValueError:
        return None


def create_app(repository: ZoneRepository, occupancy: ParkingOccupancy) -> FastAPI:
    # TODO autenticación: JWT y roles cuando A/C tengan la validación; previsto que
    #   crear y modificar sea solo admin.
    app = FastAPI(title="UrbanMove - Zonas")
    use_cases = ZoneUseCases(repository, occupancy)

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        # El Envelope exige un UUID canónico: si la cabecera no lo es, se genera uno nuevo.
        correlation_id = _canonical_uuid(request.headers.get(CORRELATION_HEADER)) or new_correlation_id()
        set_correlation_id(correlation_id)
        response = await call_next(request)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response

    # --- Errores del dominio -> HTTP ---
    @app.exception_handler(InvalidZone)
    async def _invalid_zone(request: Request, exc: InvalidZone) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(ZoneNotFound)
    async def _zone_not_found(request: Request, exc: ZoneNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ZoneInactive)
    async def _zone_inactive(request: Request, exc: ZoneInactive) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(CapacityBelowOccupancy)
    async def _capacity_below_occupancy(request: Request, exc: CapacityBelowOccupancy) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ConcurrentUpdate)
    async def _concurrent_update(request: Request, exc: ConcurrentUpdate) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(OccupancyUnavailable)
    async def _occupancy_unavailable(request: Request, exc: OccupancyUnavailable) -> JSONResponse:
        # Sin saber lo aparcado no se baja la capacidad: mejor no cambiar nada.
        return JSONResponse(status_code=503, content={"detail": "no se ha podido consultar la ocupación de la zona"})

    # --- Endpoints ---
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/zones", status_code=201, response_model=ZoneOut)
    def create_zone(body: ZoneIn, response: Response) -> ZoneOut:
        area = OperatingArea(x=body.operating_area.x, y=body.operating_area.y,
                             radius_m=body.operating_area.radius_m)
        zone = use_cases.create_zone(body.name, body.capacity, area)
        response.headers["Location"] = f"/zones/{zone.id}"
        return ZoneOut.from_zone(zone)

    @app.get("/zones", response_model=list[ZoneOut])
    def list_zones(only_active: bool | None = None) -> list[ZoneOut]:
        # Sin parámetro: todas. true: solo activas. false: solo inactivas.
        zones = repository.list_all()
        if only_active is not None:
            zones = [z for z in zones if z.active == only_active]
        return [ZoneOut.from_zone(z) for z in zones]

    @app.get("/zones/{zone_id}", response_model=ZoneOut)
    def get_zone(zone_id: UUID) -> ZoneOut:
        stored = repository.get(zone_id)
        if stored is None:
            raise ZoneNotFound(f"no existe la zona {zone_id}")
        return ZoneOut.from_zone(stored.zone)

    @app.patch("/zones/{zone_id}", response_model=ZoneOut)
    def update_zone(zone_id: UUID, body: ZonePatch) -> ZoneOut:
        zone = use_cases.update_zone(zone_id, name=body.name, capacity=body.capacity)
        return ZoneOut.from_zone(zone)

    @app.delete("/zones/{zone_id}", response_model=ZoneOut)
    def deactivate_zone(zone_id: UUID) -> ZoneOut:
        # Baja lógica: no borra, pone active=False (idempotente).
        zone = use_cases.deactivate_zone(zone_id)
        return ZoneOut.from_zone(zone)

    return app
