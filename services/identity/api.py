"""API HTTP de Identidad: traduce HTTP <-> dominio."""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from services.identity.domain.errors import (ConcurrentUpdate, EmailAlreadyRegistered, IdentityError,
                                             InvalidCredentials, InvalidRegistration, InvalidToken,
                                             WrongPassword)
from services.identity.domain.model import Role
from services.identity.domain.service import IdentityService
from urbanmove_shared.logging import get_logger, set_correlation_id

CORRELATION_HEADER = "X-Correlation-ID"
_ESTADOS = {InvalidRegistration: 422, EmailAlreadyRegistered: 409, ConcurrentUpdate: 409,
            InvalidCredentials: 401, InvalidToken: 401, WrongPassword: 403}
logger = get_logger(__name__)


class _Peticion(BaseModel):
    model_config = ConfigDict(extra="forbid")  # p. ej. un `role` en el registro se rechaza


class Credentials(_Peticion):
    email: str = Field(repr=False)
    password: str = Field(repr=False)


class RefreshRequest(_Peticion):
    refresh_token: str = Field(repr=False)


class EmailChange(_Peticion):
    email: str = Field(repr=False)
    current_password: str | None = Field(default=None, repr=False)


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


def create_app(service: IdentityService) -> FastAPI:
    app = FastAPI(title="UrbanMove - Identidad", version="1.0.0")

    @app.middleware("http")
    async def correlacion(request: Request, call_next):
        correlation_id = set_correlation_id(_uuid_o_nada(request.headers.get(CORRELATION_HEADER)))
        response = await call_next(request)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response

    @app.exception_handler(IdentityError)
    async def error_de_dominio(_: Request, exc: IdentityError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=_ESTADOS.get(type(exc), 400))

    @app.exception_handler(RequestValidationError)
    async def peticion_invalida(_: Request, exc: RequestValidationError) -> JSONResponse:
        # La respuesta por defecto de FastAPI repite lo recibido, contraseña incluida.
        errores = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": errores}, status_code=422)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/auth/register", status_code=201)
    def register(body: Credentials) -> RegisteredUser:
        account = service.register(body.email, body.password)
        logger.info("usuario registrado", extra={"user_ref": account.user_ref})
        return RegisteredUser(user_ref=account.user_ref, role=account.role)

    @app.post("/auth/login")
    def login(body: Credentials) -> TokensResponse:
        tokens = service.login(body.email, body.password)
        return TokensResponse(access_token=tokens.access_token, refresh_token=tokens.refresh_token,
                              expires_in=tokens.expires_in)

    @app.post("/auth/refresh")
    def refresh(body: RefreshRequest) -> AccessTokenResponse:
        access, expires_in = service.refresh(body.refresh_token)
        return AccessTokenResponse(access_token=access, expires_in=expires_in)

    @app.put("/auth/email", status_code=204)
    def change_email(body: EmailChange, token: TokenDeAcceso) -> None:
        """Lo llama Perfiles al cambiar el correo, para que perfil y login no se separen."""
        service.change_email(token, body.email, body.current_password)

    return app


def _uuid_o_nada(valor: str | None) -> str | None:
    """El envelope exige un UUID: un id de correlación inválido se sustituye por uno nuevo."""
    try:
        return str(uuid.UUID(valor)) if valor else None
    except ValueError:
        return None
