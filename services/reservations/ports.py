"""Puertos propios de Reservas. Los comunes (Clock...) están en `shared/`."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from services.reservations.domain.model import Reservation, VehicleInfo
from urbanmove_shared.envelope import Envelope


class ReservationRepository(Protocol):
    """Las lecturas por id ven siempre la última escritura (en DynamoDB, `ConsistentRead`)."""

    def get(self, reservation_id: str) -> Reservation | None: ...

    def create(self, reservation: Reservation, event: Envelope) -> None:
        """Guarda la reserva, ocupa el cerrojo del vehículo y guarda el evento, todo o nada.

        Lanza VehicleNotAvailable si el vehículo ya tiene una reserva activa, también si otra petición
        lo ocupa a la vez: de dos reservas simultáneas solo gana una.
        """
        ...

    def update(self, before: Reservation, after: Reservation, event: Envelope | None) -> None:
        """Guarda la transición y su evento. Si `after` ya no está activa, libera el cerrojo.

        Lanza ConcurrentUpdate si la reserva guardada ya no es `before`.
        """
        ...

    def record_rejection(self, event: Envelope, ahora: datetime) -> None:
        """Guarda solo el evento `ReservationRejected` (outbox), sin tocar ninguna reserva."""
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
