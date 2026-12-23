"""API HTTP de Mantenimiento: traduce HTTP <-> dominio."""
from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from services.maintenance.domain.errors import (ConcurrentUpdate, Forbidden, InvalidTransition, MaintenanceError,
                                                OrderAlreadyOpen, OrderNotFound)
from services.maintenance.domain.model import OrderReason, OrderStatus, TaskKind, TaskStatus, VehicleType
from services.maintenance.domain.service import MaintenanceService
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.middleware import CORRELATION_HEADER, BodyLimit, CorrelationId
from urbanmove_shared.ports import Actor, InvalidToken, TokenVerifier

_ESTADOS = {OrderNotFound: 404, OrderAlreadyOpen: 409, InvalidTransition: 409, ConcurrentUpdate: 409,
            Forbidden: 403}
logger = get_logger(__name__)


def _codificable(texto: str) -> str:
    """JSON admite medio carácter suelto ("\\ud800"), que no se puede guardar ni devolver en UTF-8."""
    try:
        texto.encode()
    except UnicodeEncodeError:
        raise ValueError("contiene caracteres no válidos") from None
    return texto


# Sin `#`, que es el separador de las claves de DynamoDB.
Identificador = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")]
Descripcion = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_codificable)]


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vehicle_id: Identificador
    vehicle_type: VehicleType
    zone_id: Identificador
    reason: OrderReason
    description: Descripcion | None = None


class TaskStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: TaskKind
    description: Descripcion | None = None


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    task_id: str
    kind: TaskKind
    status: TaskStatus
    description: str | None
    started_by: str
    started_at: datetime
    completed_at: datetime | None


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    vehicle_id: str
    vehicle_type: VehicleType
    zone_id: str
    reason: OrderReason
    status: OrderStatus
    description: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    task: TaskResponse | None = Field(description="null hasta `start-task`.")


class OrderPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    orders: list[OrderResponse]
    next_cursor: str | None


class ErrorResponse(BaseModel):
    detail: str | list[dict]
    code: str
    order_id: str | None = Field(default=None, description="Solo con `order_already_open`: la orden que ya existe.")


def _errores(*estados: int) -> dict[int | str, dict]:
    """Para la documentación de la API: todos los errores tienen la misma forma."""
    return {estado: {"model": ErrorResponse} for estado in (*estados, 422)}


def autenticar(
    request: Request,
    cabecera: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> Actor:
    if cabecera is None:
        raise InvalidToken("falta el token de acceso")
    return request.app.state.tokens.verify_access(cabecera.credentials)


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
ActorActual = Annotated[Actor, Depends(autenticar)]


def create_app(service: MaintenanceService, tokens: TokenVerifier) -> FastAPI:
    app = FastAPI(title="UrbanMove - Mantenimiento", version="1.0.0")
    app.state.tokens = tokens
    app.add_middleware(BodyLimit)
    app.add_middleware(CorrelationId)  # el último añadido es el más externo

    @app.exception_handler(MaintenanceError)
    async def error_de_dominio(_: Request, exc: MaintenanceError) -> JSONResponse:
        estado = _ESTADOS.get(type(exc), 400)
        cuerpo = {"detail": str(exc), "code": exc.code}
        if isinstance(exc, OrderAlreadyOpen):
            cuerpo["order_id"] = exc.order_id
        return JSONResponse(cuerpo, status_code=estado)

    @app.exception_handler(InvalidToken)
    async def sin_autenticar(_: Request, exc: InvalidToken) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(RequestValidationError)
    async def peticion_invalida(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Sin repetir los valores recibidos, que es lo que hace FastAPI por defecto.
        detalle = [{"loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
        return JSONResponse({"detail": detalle, "code": "invalid_request"}, status_code=422)

    @app.exception_handler(HTTPException)
    async def error_http(_: Request, exc: HTTPException) -> JSONResponse:
        """Los que genera el propio framework, como una ruta que no existe."""
        code = HTTPStatus(exc.status_code).name.lower()  # p. ej. "not_found"
        return JSONResponse({"detail": exc.detail, "code": code}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def error_inesperado(_: Request, exc: Exception) -> JSONResponse:
        # Starlette lo atiende por fuera de los middleware, así que la cabecera hay que ponerla aquí.
        # Después relanza la excepción, que queda en los logs.
        return JSONResponse({"detail": "error interno", "code": "internal_error"}, status_code=500,
                            headers={CORRELATION_HEADER: get_correlation_id() or ""})

    @app.get("/health")
    async def health() -> dict[str, str]:
        # `async`: así no espera un hilo libre detrás de las demás peticiones.
        return {"status": "ok"}

    @app.post("/maintenance/orders", status_code=201, responses=_errores(401, 403, 409))
    def create_order(body: OrderCreate, actor: ActorActual) -> OrderResponse:
        """Abre una orden. Solo puede haber una abierta por vehículo."""
        order = service.create_order(actor, body.vehicle_id, body.vehicle_type, body.zone_id, body.reason,
                                     body.description)
        logger.info("orden creada", extra={"order_id": order.order_id, "vehicle_id": order.vehicle_id})
        return OrderResponse.model_validate(order)

    @app.get("/maintenance/orders", responses=_errores(401, 403))
    def list_orders(
        actor: ActorActual,
        status: OrderStatus | None = None,
        vehicle_id: Identificador | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(min_length=1, max_length=100,
                                            description="El `next_cursor` de la página anterior.")] = None,
    ) -> OrderPageResponse:
        """De la más reciente a la más antigua. `next_cursor` es null en la última página."""
        return OrderPageResponse.model_validate(service.list_orders(actor, status, vehicle_id, limit, cursor))

    @app.get("/maintenance/orders/{order_id}", responses=_errores(401, 403, 404))
    def get_order(order_id: str, actor: ActorActual) -> OrderResponse:
        return OrderResponse.model_validate(service.get_order(actor, order_id))

    def transicion(accion: str, order) -> OrderResponse:
        logger.info(accion, extra={"order_id": order.order_id, "vehicle_id": order.vehicle_id})
        return OrderResponse.model_validate(order)

    acciones = _errores(401, 403, 404, 409)

    @app.post("/maintenance/orders/{order_id}/withdraw", responses=acciones)
    def withdraw(order_id: str, actor: ActorActual) -> OrderResponse:
        """Retira el vehículo: deja de estar disponible. La orden debe estar en CREATED."""
        return transicion("vehículo retirado", service.withdraw(actor, order_id))

    @app.post("/maintenance/orders/{order_id}/start-task", responses=acciones)
    def start_task(order_id: str, body: TaskStart, actor: ActorActual) -> OrderResponse:
        """Crea y empieza la tarea: recarga, reparación o revisión. La orden debe estar en WITHDRAWN."""
        return transicion("tarea empezada", service.start_task(actor, order_id, body.kind, body.description))

    @app.post("/maintenance/orders/{order_id}/complete", responses=acciones)
    def complete(order_id: str, actor: ActorActual) -> OrderResponse:
        """Termina la tarea: el vehículo queda listo para el servicio. La orden debe estar en IN_PROGRESS."""
        return transicion("tarea terminada", service.complete(actor, order_id))

    @app.post("/maintenance/orders/{order_id}/return-to-service", responses=acciones)
    def return_to_service(order_id: str, actor: ActorActual) -> OrderResponse:
        """Devuelve el vehículo al servicio y cierra la orden. La orden debe estar en COMPLETED."""
        return transicion("vehículo devuelto al servicio", service.return_to_service(actor, order_id))

    return app
