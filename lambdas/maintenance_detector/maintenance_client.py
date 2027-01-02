"""Cliente HTTP de la API de Mantenimiento. Con `urllib`: las Lambdas no llevan `httpx` (plan §1.1)."""
from __future__ import annotations

import json
from collections.abc import Callable
from http.client import HTTPException, HTTPResponse
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from detector import AlreadyRequested, Aviso, MaintenanceUnavailable
from urbanmove_shared.logging import get_correlation_id

TIMEOUT_SEGUNDOS = 3.0


class MaintenanceRejected(Exception):
    """Mantenimiento ha rechazado este aviso. Los demás pueden ir bien."""


class _SinRedirecciones(HTTPRedirectHandler):
    """`urllib` las seguiría con las mismas cabeceras: el token podría acabar en otro servidor."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class HttpMaintenance:
    def __init__(self, base_url: str, auth_headers: Callable[[], dict[str, str]],
                 timeout: float = TIMEOUT_SEGUNDOS) -> None:
        """`auth_headers` se llama en cada petición: el token de servicio dura muy poco."""
        try:
            url = urlsplit(base_url)
            # Sin ruta ni parámetros: se les añadiría la de Mantenimiento y la llamada acabaría en un 404.
            valida = (url.scheme in ("http", "https") and url.hostname and url.port != 0 and url.username is None
                      and url.path in ("", "/") and not url.query and not url.fragment)
        except ValueError:  # su mensaje repite parte de la URL, que podría llevar una contraseña
            valida = False
        if not valida:
            raise ValueError("la URL de Mantenimiento debe ser http(s)://host[:puerto], sin usuario ni ruta")
        self._url = f"{url.scheme}://{url.netloc}/maintenance/orders"
        self._auth_headers = auth_headers
        self._timeout = timeout
        self._opener = build_opener(_SinRedirecciones)

    def open_order(self, aviso: Aviso) -> bool:
        datos = {"vehicle_id": aviso.vehicle_id, "vehicle_type": aviso.vehicle_type, "zone_id": aviso.zone_id,
                 "reason": aviso.reason, "description": aviso.description, "detected_at": aviso.detected_at}
        cabeceras = {"Content-Type": "application/json", **self._auth_headers()}
        if correlation_id := get_correlation_id():
            cabeceras["X-Correlation-ID"] = correlation_id
        peticion = Request(self._url, json.dumps(datos).encode(), cabeceras, method="POST")
        try:
            with self._opener.open(peticion, timeout=self._timeout) as respuesta:
                estado, cuerpo = respuesta.status, _leer_json(respuesta)
        except HTTPError as exc:
            estado, cuerpo = exc.code, _leer_json(exc)
        except (OSError, HTTPException) as exc:  # sin conexión, tiempo agotado, respuesta cortada...
            raise MaintenanceUnavailable(type(exc).__name__) from None
        if estado in (200, 201) and "order_id" in cuerpo:
            return estado == 201
        code = cuerpo.get("code")
        if estado == 409 and code == "order_already_open":
            raise AlreadyRequested()
        # 401 y 403 son un fallo de configuración de L2, no del aviso; un 3xx o un 2xx sin orden, de la URL.
        if estado >= 500 or estado < 400 or estado in (401, 403, 429):
            raise MaintenanceUnavailable(f"HTTP {estado} {code}")
        raise MaintenanceRejected(f"HTTP {estado} {code}")


def _leer_json(respuesta: HTTPResponse | HTTPError) -> dict[str, Any]:
    """El cuerpo de la respuesta, o vacío si no es de Mantenimiento (p. ej. una página del balanceador)."""
    try:
        with respuesta:
            cuerpo = json.loads(respuesta.read())
    except (ValueError, OSError, HTTPException):
        return {}
    return cuerpo if isinstance(cuerpo, dict) else {}
