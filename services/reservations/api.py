"""API HTTP de Reservas: traduce HTTP <-> dominio."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException

from services.reservations.domain.errors import (AvailabilityUnavailable, ConcurrentUpdate, Forbidden,
                                                 ReservationError, ReservationExpired, ReservationNotActive,
                                                 ReservationNotFound, VehicleNotAvailable, VehicleNotFound)
from services.reservations.domain.model import Reservation, ReservationStatus
from services.reservations.domain.service import ReservationService
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import get_correlation_id
from urbanmove_shared.middleware import CORRELATION_HEADER, BodyLimit, CorrelationId
from urbanmove_shared.ports import Actor, InvalidToken, TokenVerifier
from urbanmove_shared.service_token import InvalidServiceToken, ServiceTokenVerifier

_ESTADOS = {Forbidden: 403, ReservationNotFound: 404, VehicleNotFound: 404, VehicleNotAvailable: 409,
            ReservationNotActive: 409, ReservationExpired: 409, ConcurrentUpdate: 409, AvailabilityUnavailable: 503}
# L1 llama cada minuto: lo que no quepa, en la siguiente. Una vencida sin marcar no bloquea su vehículo
# (la caduca quien lo reserve), solo retrasa que Disponibilidad lo vuelva a mostrar libre.
EXPIRACIONES_POR_LLAMADA = 500
# Si hay muchas acumuladas, caducar 500 de una en una puede tardar más de lo que L1 espera la respuesta
# (12 s, lambdas/reservation_expiration/handler.py): se para antes y devuelve las que lleva.
PLAZO_EXPIRACION = timedelta(seconds=10)


class ReservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vehicle_id: UUID


class ErrorResponse(BaseModel):
    detail: str | list[dict]
    code: str


class ReservationResponse(BaseModel):
    reservation_id: str
    vehicle_id: str
    vehicle_type: str
    zone_id: str
    status: ReservationStatus
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None
    ended_at: datetime | None

    @classmethod
    def de(cls, reservation: Reservation) -> "ReservationResponse":
        return cls(reservation_id=reservation.reservation_id, vehicle_id=reservation.vehicle_id,
                   vehicle_type=reservation.vehicle_type, zone_id=reservation.zone_id, status=reservation.status,
                   created_at=reservation.created_at, expires_at=reservation.expires_at,
                   confirmed_at=reservation.confirmed_at, ended_at=reservation.ended_at)


class ExpiredResponse(BaseModel):
    expired: int


# Texto fijo: el de `http.HTTPStatus` cambia con la versión de Python (el 422 desde 3.13), y el contrato
# exportado a contracts/openapi/ no debe depender del intérprete.
_TEXTOS = {401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 409: "Conflict",
           422: "Unprocessable Content", 503: "Service Unavailable"}


def _errores(*estados: int) -> dict[int | str, dict]:
    """Para la documentación de la API: todos los errores tienen la misma forma."""
    return {estado: {"model": ErrorResponse, "description": _TEXTOS[estado]} for estado in (*estados, 422)}


def autenticar(
    request: Request,
    cabecera: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> Actor:
    if cabecera is None:
        raise InvalidToken("falta el token de acceso")
    return request.app.state.tokens.verify_access(cabecera.credentials)


def solo_l1(
    request: Request,
    token: Annotated[str | None, Depends(APIKeyHeader(name="X-Service-Token", auto_error=False))],
) -> None:
    """Con APIKeyHeader el contrato muestra la cabecera como obligatoria; si falta, 401 (no el 403 de FastAPI)."""
    request.app.state.expiration_tokens.verify(token or "")


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
ActorActual = Annotated[Actor, Depends(autenticar)]


def _ciclo_de_vida(worker: ConsumerWorker | None, al_parar: Sequence[Callable[[], None]]):
    """Arranca el consumo de eventos con la app; al pararla, lo para y cierra lo demás (p. ej. clientes HTTP)."""
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if worker:
            worker.start()
        try:
            yield
        finally:
            if worker:
                worker.stop()
            for cerrar in al_parar:
                cerrar()
    return lifespan


def create_app(service: ReservationService, tokens: TokenVerifier, expiration_tokens: ServiceTokenVerifier,
               worker: ConsumerWorker | None = None, al_parar: Sequence[Callable[[], None]] = ()) -> FastAPI:
    app = FastAPI(title="UrbanMove - Reservas", version="1.0.0", lifespan=_ciclo_de_vida(worker, al_parar))
    app.state.tokens = tokens
    app.state.expiration_tokens = expiration_tokens
    app.add_middleware(BodyLimit)
    app.add_middleware(CorrelationId)  # el último añadido es el más externo

    @app.exception_handler(ReservationError)
    async def error_de_dominio(_: Request, exc: ReservationError) -> JSONResponse:
        cabeceras = {"Retry-After": str(exc.retry_after)} if isinstance(exc, AvailabilityUnavailable) else None
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=_ESTADOS.get(type(exc), 400),
                            headers=cabeceras)

    @app.exception_handler(InvalidToken)
    async def sin_autenticar(_: Request, exc: InvalidToken) -> JSONResponse:
        """El token es de `shared`, así que su error no es un ReservationError."""
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(InvalidServiceToken)
    async def servicio_no_valido(_: Request, exc: InvalidServiceToken) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=401)

    @app.exception_handler(RequestValidationError)
    async def peticion_invalida(_: Request, exc: RequestValidationError) -> JSONResponse:
        errores = [{"loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
        return JSONResponse({"detail": errores, "code": "invalid_request"}, status_code=422)

    @app.exception_handler(HTTPException)
    async def error_http(_: Request, exc: HTTPException) -> JSONResponse:
        """Los que genera el propio framework, como una ruta que no existe."""
        code = HTTPStatus(exc.status_code).name.lower()  # p. ej. "not_found"
        return JSONResponse({"detail": exc.detail, "code": code}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def error_inesperado(_: Request, exc: Exception) -> JSONResponse:
        # Starlette lo atiende por fuera de los middleware, así que la cabecera hay que ponerla aquí.
        return JSONResponse({"detail": "error interno", "code": "internal_error"}, status_code=500,
                            headers={CORRELATION_HEADER: get_correlation_id() or ""})

    @app.get("/health", responses={503: {"description": "El consumidor de eventos no funciona"}})
    async def health() -> JSONResponse:
        # Si el consumidor de eventos murió o no puede leer la cola, ECS debe reemplazar la tarea.
        if worker is not None and not worker.healthy:
            return JSONResponse({"status": "degraded"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.post("/reservations", status_code=201, responses=_errores(401, 403, 404, 409, 503))
    def create_reservation(body: ReservationRequest, actor: ActorActual) -> ReservationResponse:
        """Reserva un vehículo disponible. Queda PENDING y caduca si no se confirma a tiempo (`expires_at`).

        409 `vehicle_not_available` si no está disponible o alguien lo reservó antes.
        """
        return ReservationResponse.de(service.create(actor, str(body.vehicle_id)))

    @app.get("/reservations", responses=_errores(401))
    def list_reservations(actor: ActorActual,
                          limit: Annotated[int, Query(ge=1, le=50)] = 20) -> list[ReservationResponse]:
        """Las reservas del propio usuario, las más recientes primero."""
        return [ReservationResponse.de(r) for r in service.list_mine(actor, limit)]

    @app.post("/reservations/expire-due", responses=_errores(401))
    def expire_due(_: Annotated[None, Depends(solo_l1)]) -> ExpiredResponse:
        """Caduca las reservas vencidas. Solo lo llama la Lambda L1, cada minuto, con su token de servicio."""
        return ExpiredResponse(expired=service.expire_due(EXPIRACIONES_POR_LLAMADA, PLAZO_EXPIRACION))

    @app.get("/reservations/{reservation_id}", responses=_errores(401, 404))
    def get_reservation(reservation_id: UUID, actor: ActorActual) -> ReservationResponse:
        return ReservationResponse.de(service.get(actor, str(reservation_id)))

    @app.post("/reservations/{reservation_id}/confirm", responses=_errores(401, 404, 409))
    def confirm_reservation(reservation_id: UUID, actor: ActorActual) -> ReservationResponse:
        """Confirma una reserva PENDING. El plazo vuelve a empezar: es el tiempo para llegar al vehículo."""
        return ReservationResponse.de(service.confirm(actor, str(reservation_id)))

    @app.delete("/reservations/{reservation_id}", status_code=204, responses=_errores(401, 404, 409))
    def cancel_reservation(reservation_id: UUID, actor: ActorActual) -> None:
        """Cancela una reserva activa y libera el vehículo. Repetirla no falla."""
        service.cancel(actor, str(reservation_id))

    return app
