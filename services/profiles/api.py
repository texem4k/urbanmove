"""API HTTP de Perfiles: traduce HTTP <-> dominio."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, Forbidden,
                                             IdentityUnavailable, InvalidProfile, NotAuthenticated,
                                             ProfileDeactivated, ProfileError, ProfileNotFound, WrongPassword)
from services.profiles.domain.model import Actor, PersonalData, Profile
from services.profiles.domain.service import ProfileService
from services.profiles.ports import TokenVerifier
from urbanmove_shared.logging import get_logger, set_correlation_id

CORRELATION_HEADER = "X-Correlation-ID"
_ESTADOS = {InvalidProfile: 422, ProfileNotFound: 404, ProfileDeactivated: 410, ConcurrentUpdate: 409,
            EmailUnavailable: 409, NotAuthenticated: 401, Forbidden: 403, WrongPassword: 403,
            IdentityUnavailable: 503}
logger = get_logger(__name__)


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(repr=False)
    email: str = Field(repr=False)
    phone: str | None = Field(default=None, repr=False)
    current_password: str | None = Field(
        default=None, repr=False, description="Solo hace falta si el correo no es el del login.")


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
        raise NotAuthenticated("falta el token de acceso")
    return request.app.state.tokens.verify_access(cabecera.credentials)


# A nivel de módulo: con `from __future__ import annotations`, FastAPI no resuelve nombres locales.
ActorActual = Annotated[Actor, Depends(autenticar)]


def create_app(service: ProfileService, tokens: TokenVerifier) -> FastAPI:
    app = FastAPI(title="UrbanMove - Perfiles", version="1.0.0")
    app.state.tokens = tokens

    @app.middleware("http")
    async def correlacion(request: Request, call_next):
        correlation_id = set_correlation_id(_uuid_o_nada(request.headers.get(CORRELATION_HEADER)))
        response = await call_next(request)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response

    @app.exception_handler(ProfileError)
    async def error_de_dominio(_: Request, exc: ProfileError) -> JSONResponse:
        estado = _ESTADOS.get(type(exc), 400)
        cabeceras = {"WWW-Authenticate": "Bearer"} if estado == 401 else None
        return JSONResponse({"detail": str(exc)}, status_code=estado, headers=cabeceras)

    @app.exception_handler(RequestValidationError)
    async def peticion_invalida(_: Request, exc: RequestValidationError) -> JSONResponse:
        # La respuesta por defecto de FastAPI repite lo recibido, datos personales incluidos.
        errores = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": errores}, status_code=422)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/profiles/{user_ref}")
    def get_profile(user_ref: str, actor: ActorActual) -> ProfileResponse:
        return ProfileResponse.de(service.get(actor, user_ref))

    @app.put("/profiles/{user_ref}")
    def put_profile(user_ref: str, body: ProfileUpdate, actor: ActorActual) -> ProfileResponse:
        personal = PersonalData(full_name=body.full_name, email=body.email, phone=body.phone)
        return ProfileResponse.de(service.update(actor, user_ref, personal, body.current_password))

    @app.delete("/profiles/{user_ref}", status_code=204)
    def delete_profile(user_ref: str, actor: ActorActual) -> None:
        service.deactivate(actor, user_ref)
        logger.info("perfil dado de baja", extra={"user_ref": user_ref, "actor_role": actor.role})

    return app


def _uuid_o_nada(valor: str | None) -> str | None:
    """El envelope exige un UUID: un id de correlación inválido se sustituye por uno nuevo."""
    try:
        return str(uuid.UUID(valor)) if valor else None
    except ValueError:
        return None
