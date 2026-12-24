"""Tests del middleware, hablando ASGI directamente para controlar cómo llega la petición."""
import asyncio
import uuid

from urbanmove_shared import middleware
from urbanmove_shared.logging import get_correlation_id
from urbanmove_shared.middleware import MAX_BYTES, BodyLimit, CorrelationId


def _pedir(*mensajes):
    """Envía los mensajes a una app que devuelve el cuerpo. Al acabarse, el cliente se queda callado."""
    respuestas, pendientes = [], list(mensajes)

    async def app(scope, receive, send):
        mensaje = await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": mensaje["body"]})

    async def receive():
        if not pendientes:
            await asyncio.sleep(60)
        return pendientes.pop(0)

    async def send(mensaje):
        respuestas.append(mensaje)

    scope = {"type": "http", "method": "POST", "path": "/", "headers": []}
    asyncio.run(CorrelationId(BodyLimit(app))(scope, receive, send))
    return respuestas, pendientes


def _trozo(body, more_body=True):
    return {"type": "http.request", "body": body, "more_body": more_body}


def test_un_cuerpo_valido_llega_entero():
    grande = b"x" * (MAX_BYTES - 3)
    respuestas, _ = _pedir(_trozo(b"abc"), _trozo(grande, more_body=False))
    assert respuestas[0]["status"] == 200 and respuestas[1]["body"] == b"abc" + grande


def test_demasiado_grande_se_deja_de_leer():
    respuestas, sin_leer = _pedir(*[_trozo(b"x" * MAX_BYTES)] * 100)
    assert respuestas[0]["status"] == 413 and b"body_too_large" in respuestas[1]["body"]
    assert len(sin_leer) == 98


def test_demasiado_lenta(monkeypatch):
    monkeypatch.setattr(middleware, "MAX_SEGUNDOS", 0.05)
    respuestas, _ = _pedir(_trozo(b"abc"))
    assert respuestas[0]["status"] == 408 and b"request_timeout" in respuestas[1]["body"]


def test_si_el_cliente_se_va_no_hay_respuesta_ni_error():
    assert _pedir(_trozo(b"abc"), {"type": "http.disconnect"})[0] == []


def _id_de_correlacion(recibido):
    """Devuelve el id que ve el servicio y el que vuelve en la respuesta."""
    vistos, respuestas = [], []

    async def app(scope, receive, send):
        vistos.append(get_correlation_id())
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(mensaje):
        respuestas.append(mensaje)

    scope = {"type": "http", "headers": [(b"x-correlation-id", recibido)]}
    asyncio.run(CorrelationId(app)(scope, None, send))
    return vistos[0], dict(respuestas[0]["headers"])[b"x-correlation-id"].decode()


def test_respeta_el_id_de_correlacion_recibido():
    esperado = str(uuid.uuid4())
    assert _id_de_correlacion(esperado.encode()) == (esperado, esperado)


def test_cambia_un_id_de_correlacion_invalido():
    visto, devuelto = _id_de_correlacion(b"no-es-un-uuid")
    assert visto == devuelto == str(uuid.UUID(visto))
