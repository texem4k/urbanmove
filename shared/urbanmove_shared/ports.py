"""Puertos: lo que el dominio necesita del exterior, sin saber si es AWS o memoria.

Un `Protocol` es solo la lista de métodos que debe tener un adaptador. El código de
los servicios depende de estos puertos; `adapters/aws` los implementa con boto3 y
`adapters/memory` con estructuras de Python (para los tests, sin AWS).
Solo biblioteca estándar. Todo es síncrono, como boto3 y las Lambdas.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import BinaryIO, Protocol, runtime_checkable

from urbanmove_shared.envelope import Envelope

# Temas de eventos (plan §5)
TOPIC_DOMAIN = "domain"
TOPIC_INTERACTIONS = "interactions"
TOPIC_PLATFORM = "platform"

# Zona del lake donde solo se añade: ningún `put` sustituye un objeto que ya exista (plan §7.3)
RAW_PREFIX = "raw/"


@dataclass(frozen=True)
class Delivery:
    """Un evento recibido, pendiente de confirmar. `receipt` identifica el mensaje ante la cola."""
    envelope: Envelope
    receipt: str


@runtime_checkable
class EventPublisher(Protocol):
    def publish(self, topic: str, envelope: Envelope) -> None: ...


@runtime_checkable
class EventConsumer(Protocol):
    def poll(self, max_messages: int = 10) -> list[Delivery]:
        """Devuelve hasta `max_messages` eventos. Si no se confirman con `ack`, se reintentan."""
        ...

    def ack(self, delivery: Delivery) -> None:
        """Confirma que el evento se procesó bien y no debe volver a entregarse."""
        ...


@runtime_checkable
class ObjectStore(Protocol):
    """Sin `delete` a propósito: los datos en bruto son inmutables (plan §0, "nada se borra")."""

    def put(self, key: str, content: bytes, *, overwrite: bool = False) -> None:
        """Lanza `FileExistsError` si la clave ya existe, salvo con `overwrite=True`, pensado para
        rehacer lo derivado (`trusted/`, `curated/`...). En `raw/` falla siempre, aun con `overwrite`."""
        ...

    def get(self, key: str) -> bytes: ...

    def list(self, prefix: str = "") -> list[str]: ...


@runtime_checkable
class StreamingObjectStore(ObjectStore, Protocol):
    """ObjectStore que además permite leer sin cargar el objeto entero en memoria."""

    def open_stream(self, key: str) -> BinaryIO:
        """Lectura secuencial. Quien lo reciba debe cerrarlo."""
        ...

    def open_seekable(self, key: str) -> BinaryIO:
        """Lectura con seek (p. ej. Parquet). Quien lo reciba debe cerrarlo."""
        ...


@runtime_checkable
class MetricsSink(Protocol):
    def emit(self, name: str, value: float, unit: str = "Count", dimensions: dict[str, str] | None = None) -> None: ...


@runtime_checkable
class SecretStore(Protocol):
    def get(self, name: str) -> str:
        """Devuelve el secreto. Quien lo use nunca debe escribirlo en logs ni en mensajes de error."""
        ...


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime:
        """Hora actual en UTC (con zona horaria). En tests se sustituye por una hora fija."""
        ...


@dataclass(frozen=True)
class Actor:
    """Quién hace una petición, según su token. Qué puede hacer cada rol lo decide cada servicio."""
    user_ref: str
    role: str
    auth_time: datetime  # cuándo se introdujo la contraseña; renovar el token no lo cambia
    # Para llamar a otro servicio en nombre de esta persona. Fuera del `repr`: no debe acabar en los logs.
    access_token: str | None = field(default=None, repr=False, compare=False)


class InvalidToken(Exception):
    """El token falta o no es válido. En una API corresponde a un 401."""
    code = "invalid_token"


@runtime_checkable
class TokenVerifier(Protocol):
    def verify_access(self, token: str) -> Actor:
        """Lanza InvalidToken si el token no es un access token válido."""
        ...


@runtime_checkable
class ProcessedEvents(Protocol):
    """Registro de eventos procesados. La entrega es at-least-once: hay que deduplicar.

    Ciclo: `try_start` (toma un alquiler) -> procesar -> `complete`. Si el proceso se cae a
    mitad, el alquiler caduca y la reentrega puede volver a procesar el evento."""

    def try_start(self, event_id: str) -> bool:
        """True si este proceso debe procesar el evento: es nuevo, o su alquiler anterior caducó.
        False si ya está hecho o lo está procesando otro con el alquiler vigente: `is_done` los distingue."""
        ...

    def is_done(self, event_id: str) -> bool:
        """True si el evento ya se procesó entero. Un evento a medias no cuenta: puede que nadie lo termine."""
        ...

    def complete(self, event_id: str) -> None:
        """Marca el evento como procesado para siempre (hasta que caduque el registro)."""
        ...

    def release(self, event_id: str) -> None:
        """Libera el alquiler tras un fallo, para que el reintento pueda procesarlo ya."""
        ...
