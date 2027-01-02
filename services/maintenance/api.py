"""API HTTP de Mantenimiento: traduce HTTP <-> dominio."""
from __future__ import annotations

from datetime import datetime, timezone
from http import HTTPStatus
from typing import Annotated

from uuid import UUID
from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from services.maintenance.domain.errors import (AvailabilityUnavailable, ConcurrentUpdate, Forbidden, InvalidTransition,
                                                MaintenanceError, OrderAlreadyOpen, OrderNotFound, RepairNotAllowed,
                                                TaskChanged, VehicleNotFound, VehicleNotWithdrawable)
from services.maintenance.domain.model import (CURSOR_PATTERN, OrderReason, OrderStatus, MaintenanceTask, TaskResult,
                                               TaskStatus, VehicleType)
from services.maintenance.domain.service import MaintenanceService
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.middleware import CORRELATION_HEADER, BodyLimit, CorrelationId
from urbanmove_shared.ports import Actor, InvalidToken, TokenVerifier
from urbanmove_shared.service_token import InvalidServiceToken, ServiceTokenVerifier

_ESTADOS = {OrderNotFound: 404, VehicleNotFound: 404, OrderAlreadyOpen: 409, InvalidTransition: 409,
            ConcurrentUpdate: 409, VehicleNotWithdrawable: 409, TaskChanged: 409, RepairNotAllowed: 409,
            Forbidden: 403, AvailabilityUnavailable: 503}
# Quién firma lo que pide L2. No es una persona: nunca ha introducido una contraseña.
DETECTOR = Actor("maintenance-detector", "maintenance", datetime.min.replace(tzinfo=timezone.utc))
logger = get_logger(__name__)


def _codificable(texto: str) -> str:
    """JSON admite medio carácter suelto ("\\ud800"), que no se puede guardar ni devolver en UTF-8."""
    try:
        texto.encode()
    except UnicodeEncodeError:
        raise ValueError("contiene caracteres no válidos") from None
    return texto


# Sin `#`, que es el separador de las claves de DynamoDB. No empieza por punto: `..` cambiaría la ruta
# al consultar el vehículo en Disponibilidad.
#Identificador = Annotated[str, Field(pattern=r"^[A-Za-z0-9_:-][A-Za-z0-9._:-]{0,63}$")]
Descripcion = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_codificable)]


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vehicle_id: UUID
    vehicle_type: VehicleType
    zone_id: UUID
    reason: OrderReason
    description: Descripcion | None = None
    detected_at: AwareDatetime | None = Field(
        default=None, description="Cuándo se detectó el problema; por defecto, ahora. Si el vehículo ya tiene una "
                                  "orden abierta, sirve para descartar avisos atrasados.")


class TaskStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Descripcion | None = None


class ServiceReturn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zone_id: UUID | None = Field(default=None, description="Dónde se deja, si no es la zona de la orden.")


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID = Field(description="La tarea que se ha verificado: el `task.task_id` de la orden.")
    result: TaskResult = Field(description="OK si se ha comprobado que el vehículo se puede volver a usar.")
    notes: Descripcion | None = None


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    task_id: str
    kind: MaintenanceTask
    status: TaskStatus
    description: str | None
    started_by: str
    started_at: datetime
    completed_at: datetime | None
    result: TaskResult | None = Field(description="El de la última verificación; null si no ha habido ninguna.")
    verified_by: str | None
    notes: str | None


class NoticeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reason: OrderReason
    detected_at: datetime
    description: str | None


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
    withdrawn_by: str | None
    completed_by: str | None
    returned_by: str | None
    previous_order_id: str | None = Field(description="La orden de la que nació, si nació de otra.")
    next_order_id: str | None = Field(description="La orden que se abrió al cerrar esta, si se abrió alguna.")
    notices: list[NoticeResponse] = Field(description="Lo que se ha pedido para el vehículo con esta orden abierta. "
                                                      "Se atiende al acabarla, en `next_order_id`.")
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


def autenticar_o_l2(
    request: Request,
    cabecera: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
    token: Annotated[str | None, Depends(APIKeyHeader(name="X-Service-Token", auto_error=False))],
) -> Actor:
    """Con token de servicio, es L2; si no, una persona. Un token de servicio malo no se ignora aunque el otro valga."""
    if token is None:
        return autenticar(request, cabecera)
    request.app.state.detector_tokens.verify(token)
    return DETECTOR


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
ActorActual = Annotated[Actor, Depends(autenticar)]
ActorOL2 = Annotated[Actor, Depends(autenticar_o_l2)]


def create_app(service: MaintenanceService, tokens: TokenVerifier, detector_tokens: ServiceTokenVerifier) -> FastAPI:
    app = FastAPI(title="UrbanMove - Mantenimiento", version="1.0.0")
    app.state.tokens = tokens
    app.state.detector_tokens = detector_tokens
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

    @app.exception_handler(InvalidServiceToken)
    async def servicio_no_valido(_: Request, exc: InvalidServiceToken) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=401)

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

    @app.post("/maintenance/orders", status_code=201, responses=_errores(401, 403, 409) | {
        200: {"model": OrderResponse, "description": "El vehículo ya tenía una orden abierta: es la que se devuelve."}})
    def create_order(body: OrderCreate, actor: ActorOL2, response: Response) -> OrderResponse:
        """Abre una orden (201). Solo puede haber una abierta por vehículo: si ya la hay, la devuelve (200) con lo que
        se pide apuntado en `notices`, y la orden nueva se abre al acabar esa. Si el motivo ya está en
        `notices` o es el de la orden abierta, responde 409 `order_already_open`. El de la orden abierta sí se apunta si
        está en COMPLETED y el problema se detectó después de terminar la tarea.

        Es la única acción que también admite el token de servicio de L2 (`X-Service-Token`)."""
        order, nueva = service.create_order(actor, str(body.vehicle_id), body.vehicle_type, str(body.zone_id),
                                            body.reason, body.description, body.detected_at)
        if not nueva:
            response.status_code = 200
        logger.info("orden creada" if nueva else "el vehículo ya tenía una orden abierta",
                    extra={"order_id": order.order_id, "vehicle_id": order.vehicle_id})
        return OrderResponse.model_validate(order)

    @app.get("/maintenance/orders", responses=_errores(401, 403))
    def list_orders(
        actor: ActorActual,
        status: OrderStatus | None = None,
        vehicle_id: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(pattern=CURSOR_PATTERN,
                                            description="El `next_cursor` de la página anterior.")] = None,
    ) -> OrderPageResponse:
        """De la más reciente a la más antigua. `next_cursor` es null en la última página."""
        vehiculo = str(vehicle_id) if vehicle_id else None
        return OrderPageResponse.model_validate(service.list_orders(actor, status, vehiculo, limit, cursor))

    @app.get("/maintenance/orders/{order_id}", responses=_errores(401, 403, 404))
    def get_order(order_id: str, actor: ActorActual) -> OrderResponse:
        return OrderResponse.model_validate(service.get_order(actor, order_id))

    def transicion(accion: str, order) -> OrderResponse:
        logger.info(accion, extra={"order_id": order.order_id, "vehicle_id": order.vehicle_id})
        return OrderResponse.model_validate(order)

    acciones = _errores(401, 403, 404, 409)

    @app.post("/maintenance/orders/{order_id}/withdraw", responses=_errores(401, 403, 404, 409, 503))
    def withdraw(order_id: str, actor: ActorActual) -> OrderResponse:
        """Retira el vehículo: deja de estar disponible. La orden debe estar en CREATED y el vehículo,
        en AVAILABLE o LOW_BATTERY."""
        return transicion("vehículo retirado", service.withdraw(actor, order_id))

    @app.post("/maintenance/orders/{order_id}/start-task", responses=acciones)
    def start_task(order_id: str, actor: ActorActual, body: TaskStart | None = None) -> OrderResponse:
        """Empieza la tarea que toca según el motivo: recarga (LOW_BATTERY), reparación (BREAKDOWN) o revisión
        (REVIEW_DUE). La orden debe estar en WITHDRAWN."""
        return transicion("tarea empezada",
                          service.start_task(actor, order_id, body.description if body else None))

    @app.post("/maintenance/orders/{order_id}/switch-to-repair", status_code=201, responses=acciones)
    def switch_to_repair(order_id: str, actor: ActorActual, body: TaskStart | None = None) -> OrderResponse:
        """Cierra la orden de recarga o revisión (REPLACED) y abre otra con la reparación ya empezada, si al verificar
        el vehículo ha aparecido una avería. Devuelve la nueva. La orden debe estar en IN_PROGRESS y con la última
        verificación en FAILED."""
        return transicion("orden sustituida por una de reparación",
                          service.switch_to_repair(actor, order_id, body.description if body else None))

    @app.post("/maintenance/orders/{order_id}/complete", responses=acciones)
    def complete(order_id: str, body: Verification, actor: ActorActual) -> OrderResponse:
        """Anota la verificación del vehículo. Con OK, la orden pasa a COMPLETED y el vehículo queda listo para el
        servicio; con FAILED, sigue en IN_PROGRESS y se puede volver a verificar. La orden debe estar en IN_PROGRESS.

        Si hay avisos pendientes, con OK pasa a REPLACED y la reparación, recarga o revisión que toque queda empezada
        en la orden `next_order_id`."""
        return transicion("vehículo verificado",
                          service.complete(actor, order_id, str(body.task_id), body.result, body.notes))

    @app.post("/maintenance/orders/{order_id}/return-to-service", responses=acciones)
    def return_to_service(order_id: str, actor: ActorActual, body: ServiceReturn | None = None) -> OrderResponse:
        """Devuelve el vehículo al servicio y cierra la orden. La orden debe estar en COMPLETED. Si llegó algún aviso
        después de completarla, abre la orden siguiente (`next_order_id`)."""
        return transicion("vehículo devuelto al servicio",
                          service.return_to_service(actor, order_id, str(body.zone_id) if body and body.zone_id else None))

    return app
