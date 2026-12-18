"""Puertos: lo que el dominio necesita del exterior, sin saber si es AWS o memoria.

Un `Protocol` es solo la lista de métodos que debe tener un adaptador. El código de
los servicios depende de estos puertos; `adapters/aws` los implementa con boto3 y
`adapters/memory` con estructuras de Python (para los tests, sin AWS).
Solo biblioteca estándar. Todo es síncrono, como boto3 y las Lambdas.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Protocol, runtime_checkable

from urbanmove_shared.envelope import Envelope

# Temas de eventos (plan §5)
TOPIC_DOMAIN = "domain"
TOPIC_INTERACTIONS = "interactions"
TOPIC_PLATFORM = "platform"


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

    def put(self, key: str, content: bytes) -> None: ...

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


@runtime_checkable
class ProcessedEvents(Protocol):
    """Registro de `event_id` ya procesados. La entrega es at-least-once: hay que deduplicar."""

    def mark_if_new(self, event_id: str) -> bool:
        """True si es la primera vez (y lo marca); False si ya se había procesado."""
        ...

    def forget(self, event_id: str) -> None:
        """Quita la marca, para reintentar un evento cuyo procesamiento falló."""
        ...
