"""API HTTP de Identidad: traduce HTTP <-> dominio."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from services.identity.domain.errors import (ConcurrentUpdate, EmailAlreadyRegistered, IdentityError,
                                             InvalidCredentials, InvalidEmail, InvalidPassword,
                                             InvalidServiceToken, InvalidToken,
                                             TooManyAttempts, TooManyEmailChanges, WrongPassword)
from services.identity.domain.model import Role
from services.identity.domain.service import IdentityService
from services.identity.ports import TokenService
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.middleware import CORRELATION_HEADER, BodyLimit, CorrelationId

_ESTADOS = {InvalidEmail: 422, InvalidPassword: 422, EmailAlreadyRegistered: 409, ConcurrentUpdate: 409,
            TooManyEmailChanges: 429, TooManyAttempts: 429, InvalidCredentials: 401, InvalidToken: 401, InvalidServiceToken: 401,
            WrongPassword: 403}
logger = get_logger(__name__)


def _codificable(texto: str) -> str:
    """JSON admite medio carácter suelto ("\\ud800"), que no se puede guardar ni devolver en UTF-8."""
    try:
        texto.encode()
    except UnicodeEncodeError:
        raise ValueError("contiene caracteres no válidos") from None
    return texto


Texto = Annotated[str, AfterValidator(_codificable)]


class _Peticion(BaseModel):
    model_config = ConfigDict(extra="forbid")  # p. ej. un `role` en el registro se rechaza


class Credentials(_Peticion):
    email: Texto = Field(repr=False)
    password: Texto = Field(repr=False)


class RefreshRequest(_Peticion):
    refresh_token: Texto = Field(repr=False)


class EmailChangeRequest(_Peticion):
    email: Texto = Field(repr=False)
    current_password: Texto | None = Field(default=None, repr=False)
    profile_version: int = Field(ge=0, lt=2**53)


class EmailChangeReserved(BaseModel):
    change_id: str = Field(description="Va en el `email_change_id` del evento `UserProfileUpdated`.")


class ErrorResponse(BaseModel):
    detail: str | list[dict]
    code: str


# Texto fijo: el de `http.HTTPStatus`, que FastAPI usaría, cambia con la versión de Python (el 422
# desde 3.13), y el contrato exportado a contracts/openapi/ no debe depender del intérprete.
_TEXTOS = {401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 409: "Conflict", 410: "Gone",
           422: "Unprocessable Content", 429: "Too Many Requests", 503: "Service Unavailable"}


def _errores(*estados: int) -> dict[int | str, dict]:
    """Para la documentación de la API: todos los errores tienen la misma forma."""
    return {estado: {"model": ErrorResponse, "description": _TEXTOS[estado]} for estado in (*estados, 422)}


class RegisteredUser(BaseModel):
    user_ref: str
    role: Role


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class TokensResponse(AccessTokenResponse):
    refresh_token: str


def token_de_acceso(
    cabecera: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> str:
    if cabecera is None:
        raise InvalidToken("falta el token de acceso")
    return cabecera.credentials


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
TokenDeAcceso = Annotated[str, Depends(token_de_acceso)]



def solo_perfiles(request: Request, x_service_token: Annotated[str, Header()] = "") -> None:
    """La reserva de correo se fía de la versión del perfil que recibe, así que no puede enviarla un usuario."""
    request.app.state.tokens.verify_service(x_service_token)


def _ciclo_de_vida(worker: ConsumerWorker | None):
    """Arranca el consumo de eventos con la app y lo para con ella."""
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if worker:
            worker.start()
        try:
            yield
        finally:
            if worker:
                worker.stop()
    return lifespan


def create_app(service: IdentityService, tokens: TokenService, worker: ConsumerWorker | None = None) -> FastAPI:
    app = FastAPI(title="UrbanMove - Identidad", version="1.0.0", lifespan=_ciclo_de_vida(worker))
    app.state.tokens = tokens
    app.add_middleware(BodyLimit)
    app.add_middleware(CorrelationId)  # el último añadido es el más externo

    @app.exception_handler(IdentityError)
    async def error_de_dominio(_: Request, exc: IdentityError) -> JSONResponse:
        estado = _ESTADOS.get(type(exc), 400)
        cabeceras = {"WWW-Authenticate": "Bearer"} if estado == 401 else None
        if isinstance(exc, TooManyAttempts):
            cabeceras = {"Retry-After": str(exc.retry_after)}
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=estado, headers=cabeceras)

    @app.exception_handler(RequestValidationError)
    async def peticion_invalida(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": _sin_lo_recibido(exc), "code": "invalid_request"}, status_code=422)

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

    @app.get("/health", responses={503: {"description": "El consumidor de eventos no funciona"}})
    async def health() -> JSONResponse:
        # `async`: así no espera un hilo libre detrás de los logins, que los ocupan calculando.
        # Si el consumidor de eventos murió o no puede leer la cola, ECS debe reemplazar la tarea.
        if worker is not None and not worker.healthy:
            return JSONResponse({"status": "degraded"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.post("/auth/register", status_code=201, responses=_errores(409))
    def register(body: Credentials) -> RegisteredUser:
        """Crea una cuenta con rol `user`. Los datos personales se rellenan después en Perfiles."""
        account = service.register(body.email, body.password)
        logger.info("usuario registrado", extra={"user_ref": account.user_ref})
        return RegisteredUser(user_ref=account.user_ref, role=account.role)

    @app.post("/auth/login", responses=_errores(401, 429))
    def login(body: Credentials) -> TokensResponse:
        """Devuelve un token de acceso, para los demás servicios, y otro de refresco, para renovarlo aquí."""
        tokens = service.login(body.email, body.password)
        return TokensResponse(access_token=tokens.access_token, refresh_token=tokens.refresh_token,
                              expires_in=tokens.expires_in)

    @app.post("/auth/refresh", responses=_errores(401))
    def refresh(body: RefreshRequest) -> AccessTokenResponse:
        """Renueva el token de acceso. El de refresco sigue siendo el mismo hasta que caduca."""
        access, expires_in = service.refresh(body.refresh_token)
        return AccessTokenResponse(access_token=access, expires_in=expires_in)

    @app.post("/auth/sessions/revoke", status_code=204, responses=_errores(401, 409))
    def revoke_sessions(token: TokenDeAcceso) -> None:
        """Cierra todas las sesiones: ningún refresh token anterior sirve ya. Los access tokens ya emitidos
        siguen valiendo hasta que caducan (15 minutos como máximo)."""
        service.revoke_sessions(token)

    @app.post("/auth/email-changes", dependencies=[Depends(solo_perfiles)], responses=_errores(401, 403, 409, 429))
    def reserve_email(body: EmailChangeRequest, token: TokenDeAcceso) -> EmailChangeReserved:
        """Solo lo puede llamar Perfiles, antes de guardar un correo nuevo. El login no cambia hasta que
        llega un evento `UserProfileUpdated` con el `email_change_id` devuelto. Repetir la petición con el
        mismo correo y la misma `profile_version` devuelve el mismo id."""
        change_id = service.reserve_email(token, body.email, body.current_password, body.profile_version)
        return EmailChangeReserved(change_id=change_id)

    return app


def _sin_lo_recibido(exc: RequestValidationError) -> list[dict]:
    """La respuesta por defecto de FastAPI repite lo recibido, contraseña incluida."""
    errores = []
    for error in exc.errors():
        # En un campo desconocido, hasta el nombre lo ha escrito el cliente.
        donde = error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]
        errores.append({"loc": list(donde), "msg": error["msg"]})
    return errores
