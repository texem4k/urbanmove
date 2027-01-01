"""Puertos propios de Reservas. Los comunes (Clock...) están en `shared/`."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from services.reservations.domain.model import Reservation, VehicleInfo
from urbanmove_shared.envelope import Envelope


@dataclass(frozen=True)
class Takeover:
    """Una reserva vencida que aún tiene el cerrojo del vehículo: `create` la caduca y ocupa el cerrojo a la vez."""
    before: Reservation
    after: Reservation  # `before` ya caducada
    event: Envelope  # su `ReservationExpired`


class ReservationRepository(Protocol):
    """Las lecturas por id ven siempre la última escritura (en DynamoDB, `ConsistentRead`)."""

    def get(self, reservation_id: str) -> Reservation | None: ...

    def create(self, reservation: Reservation, event: Envelope, takeover: Takeover | None = None) -> Reservation:
        """Guarda la reserva, ocupa el cerrojo del vehículo y guarda el evento, todo o nada. Devuelve lo guardado.

        Con `takeover`, en la misma transacción caduca la reserva que tenía el cerrojo y guarda su evento.
        Lanza VehicleNotAvailable si el cerrojo no está como se esperaba (otra reserva activa, u otra
        petición que lo ocupa a la vez): de dos reservas simultáneas solo gana una.
        """
        ...

    def holder(self, vehicle_id: str) -> Reservation | None:
        """La reserva que tiene ocupado el cerrojo del vehículo, o None si está libre."""
        ...

    def update(self, before: Reservation, after: Reservation, event: Envelope | None,
               ahora: datetime) -> Reservation:
        """Guarda la transición y su evento. Si `after` ya no está activa, libera el cerrojo. Devuelve lo guardado.

        Lanza ConcurrentUpdate si la reserva guardada ya no es `before`.
        """
        ...

    def list_by_user(self, user_ref: str, limit: int) -> list[Reservation]:
        """Las más recientes primero. Puede ir unos instantes por detrás de la última escritura."""
        ...

    def due(self, ahora: datetime, limit: int) -> list[str]:
        """Ids de reservas activas con el plazo vencido, como mucho `limit`.

        Puede ir unos instantes por detrás: quien expira vuelve a leer cada reserva antes de cambiarla.
        """
        ...


class VehicleCatalog(Protocol):
    """Disponibilidad: el estado, el tipo y la zona de un vehículo."""

    def get(self, vehicle_id: str) -> VehicleInfo:
        """Lanza VehicleNotFound o AvailabilityUnavailable."""
        ...
