"""API HTTP de Perfiles: traduce HTTP <-> dominio."""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, Forbidden,
                                             IdentityUnavailable, InvalidProfile,
                                             ProfileDeactivated, ProfileError, ProfileNotFound,
                                             RecentLoginRequired, TooManyAttempts, TooManyEmailChanges,
                                             WrongPassword)
from services.profiles.domain.model import PersonalData, Profile
from services.profiles.domain.service import ProfileService
from urbanmove_shared.consumer_loop import ConsumerWorker
from urbanmove_shared.logging import get_correlation_id, get_logger
from urbanmove_shared.middleware import CORRELATION_HEADER, BodyLimit, CorrelationId
from urbanmove_shared.ports import Actor, InvalidToken, TokenVerifier

_ESTADOS = {InvalidProfile: 422, ProfileNotFound: 404, ProfileDeactivated: 410, ConcurrentUpdate: 409,
            EmailUnavailable: 409, Forbidden: 403, WrongPassword: 403,
            RecentLoginRequired: 403, TooManyEmailChanges: 429, TooManyAttempts: 429, IdentityUnavailable: 503}
logger = get_logger(__name__)


def _codificable(texto: str) -> str:
    """JSON admite medio carácter suelto ("\\ud800"), que no se puede guardar ni devolver en UTF-8."""
    try:
        texto.encode()
    except UnicodeEncodeError:
        raise ValueError("contiene caracteres no válidos") from None
    return texto


Texto = Annotated[str, AfterValidator(_codificable)]


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: Texto = Field(repr=False)
    email: Texto = Field(repr=False)
    phone: Texto | None = Field(default=None, repr=False)
    current_password: Texto | None = Field(
        default=None, repr=False, description="Solo hace falta si el correo no es el del login.")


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


class ProfileResponse(BaseModel):
    """Los datos personales son null mientras el usuario no los haya rellenado."""
    user_ref: str
    full_name: str | None = Field(repr=False)
    email: str | None = Field(repr=False)
    phone: str | None = Field(repr=False)
    created_at: datetime
    updated_at: datetime

    @classmethod
    def de(cls, profile: Profile) -> "ProfileResponse":
        personal = profile.personal
        return cls(
            user_ref=profile.user_ref,
            full_name=personal.full_name if personal else None,
            email=personal.email if personal else None,
            phone=personal.phone if personal else None,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )


def autenticar(
    request: Request,
    cabecera: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> Actor:
    if cabecera is None:
        raise InvalidToken("falta el token de acceso")
    return request.app.state.tokens.verify_access(cabecera.credentials)


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
ActorActual = Annotated[Actor, Depends(autenticar)]

# Ningún perfil puede tener otro `user_ref`: los de Identidad son 64 caracteres hexadecimales. El margen
# de caracteres es para los seudónimos de prueba. Uno muy largo, además, no cabe en una clave de DynamoDB.
_PATRON_USER_REF = re.compile(r"[0-9A-Za-z_-]{1,64}")


def ref_posible(user_ref: str) -> str:
    if not _PATRON_USER_REF.fullmatch(user_ref):
        raise ProfileNotFound("el perfil no existe")
    return user_ref


UserRef = Annotated[str, Depends(ref_posible)]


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


def create_app(service: ProfileService, tokens: TokenVerifier, worker: ConsumerWorker | None = None) -> FastAPI:
    app = FastAPI(title="UrbanMove - Perfiles", version="1.0.0", lifespan=_ciclo_de_vida(worker))
    app.state.tokens = tokens
    app.add_middleware(BodyLimit)
    app.add_middleware(CorrelationId)  # el último añadido es el más externo

    @app.exception_handler(ProfileError)
    async def error_de_dominio(_: Request, exc: ProfileError) -> JSONResponse:
        cabeceras = {"Retry-After": str(exc.retry_after)} if isinstance(exc, TooManyAttempts) else None
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=_ESTADOS.get(type(exc), 400),
                            headers=cabeceras)

    @app.exception_handler(InvalidToken)
    async def sin_autenticar(_: Request, exc: InvalidToken) -> JSONResponse:
        """El token es de `shared`, así que su error no es un ProfileError."""
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})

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
        # `async`: así no espera un hilo libre detrás de las demás peticiones.
        # Si el consumidor de eventos murió o no puede leer la cola, ECS debe reemplazar la tarea.
        if worker is not None and not worker.healthy:
            return JSONResponse({"status": "degraded"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/profiles/{user_ref}", responses=_errores(401, 403, 404, 410))
    def get_profile(user_ref: UserRef, actor: ActorActual) -> ProfileResponse:
        """Pueden leerlo el propio usuario y `admin`."""
        return ProfileResponse.de(service.get(actor, user_ref))

    @app.put("/profiles/{user_ref}", responses=_errores(401, 403, 409, 410, 429, 503))
    def put_profile(user_ref: UserRef, body: ProfileUpdate, actor: ActorActual) -> ProfileResponse:
        """Sustituye el perfil completo. Solo puede hacerlo el propio usuario.

        Cambiar el correo cambia también el del login, unos segundos después.
        """
        personal = PersonalData(full_name=body.full_name, email=body.email, phone=body.phone)
        return ProfileResponse.de(service.update(actor, user_ref, personal, body.current_password))

    @app.delete("/profiles/{user_ref}", status_code=204, responses=_errores(401, 403, 404, 409))
    def delete_profile(user_ref: UserRef, actor: ActorActual) -> None:
        """Marca el perfil como dado de baja. Pueden hacerlo el propio usuario y `admin`.

        Exige haber iniciado sesión hace menos de 5 minutos; renovar el token no cuenta.
        """
        service.deactivate(actor, user_ref)
        logger.info("perfil dado de baja", extra={"user_ref": user_ref, "actor_role": actor.role})

    return app


def _sin_lo_recibido(exc: RequestValidationError) -> list[dict]:
    """La respuesta por defecto de FastAPI repite lo recibido, datos personales incluidos."""
    errores = []
    for error in exc.errors():
        # En un campo desconocido, hasta el nombre lo ha escrito el cliente.
        donde = error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]
        errores.append({"loc": list(donde), "msg": error["msg"]})
    return errores
