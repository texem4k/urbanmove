"""Middleware HTTP de los servicios: id de correlación y límites de tamaño y tiempo de las peticiones.

Son ASGI puro, no `@app.middleware`, que exige responder siempre: si el cliente se va a mitad de
la petición no hay a quién responder.
Requiere starlette (viene con FastAPI) y Python 3.11.
"""
from __future__ import annotations

import asyncio
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from urbanmove_shared.logging import set_correlation_id

CORRELATION_HEADER = "X-Correlation-ID"
MAX_BYTES = 16 * 1024  # las peticiones de los servicios son JSON pequeños
MAX_SEGUNDOS = 10.0    # para recibir la petición completa


class CorrelationId:
    """Fija el id de la petición, que heredan los logs y los eventos, y lo devuelve en la respuesta."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        correlation_id = set_correlation_id(_uuid_o_nada(Headers(scope=scope).get(CORRELATION_HEADER)))

        async def enviar(mensaje: Message) -> None:
            if mensaje["type"] == "http.response.start":
                MutableHeaders(scope=mensaje)[CORRELATION_HEADER] = correlation_id
            await send(mensaje)

        await self._app(scope, receive, enviar)


class BodyLimit:
    """Rechaza las peticiones demasiado grandes sin cargarlas en memoria, y las demasiado lentas.

    Cuenta los bytes que llegan de verdad: `Content-Length` puede faltar o mentir.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        cuerpo = bytearray()
        quedan_datos = True
        try:
            async with asyncio.timeout(MAX_SEGUNDOS):
                while quedan_datos:
                    mensaje = await receive()
                    if mensaje["type"] == "http.disconnect":
                        return
                    cuerpo += mensaje.get("body", b"")
                    quedan_datos = mensaje.get("more_body", False)
                    if len(cuerpo) > MAX_BYTES:
                        rechazo = _rechazo(413, "body_too_large", "la petición es demasiado grande")
                        await rechazo(scope, receive, send)
                        return
        except TimeoutError:
            await _rechazo(408, "request_timeout", "la petición ha tardado demasiado")(scope, receive, send)
            return

        entregado = False

        async def recibir() -> Message:
            nonlocal entregado
            if entregado:
                return await receive()
            entregado = True
            return {"type": "http.request", "body": bytes(cuerpo), "more_body": False}

        await self._app(scope, recibir, send)


def _rechazo(estado: int, code: str, detail: str) -> JSONResponse:
    # Se cierra la conexión: queda petición sin leer.
    return JSONResponse({"detail": detail, "code": code}, status_code=estado, headers={"Connection": "close"})


def _uuid_o_nada(valor: str | None) -> str | None:
    """El envelope exige un UUID: un id de correlación inválido se sustituye por uno nuevo."""
    try:
        return str(uuid.UUID(valor)) if valor else None
    except ValueError:
        return None
