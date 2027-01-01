"""Modelo de Reservas: la reserva y sus transiciones, como funciones puras.

Estados (plan §3.2): PENDING -> CONFIRMED -> COMPLETED, y CANCELLED o EXPIRED desde PENDING o CONFIRMED.

Plazo: una reserva PENDING caduca `ttl` después de crearse; al confirmarla, el plazo vuelve a empezar
(el tiempo para llegar al vehículo). Las dos caducan, así que ningún vehículo queda bloqueado para siempre.
Pasado el plazo, la reserva ya no admite acciones del usuario aunque L1 aún no la haya marcado.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from services.reservations.domain.errors import ReservationExpired, ReservationNotActive


class ReservationStatus(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


ACTIVE_STATUSES = frozenset({ReservationStatus.PENDING, ReservationStatus.CONFIRMED})


@dataclass(frozen=True)
class VehicleInfo:
    """Lo que Disponibilidad sabe del vehículo. `zone_id` es None si no está aparcado."""
    vehicle_id: str
    vehicle_type: str
    state: str
    zone_id: str | None


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    user_ref: str
    vehicle_id: str
    vehicle_type: str
    zone_id: str
    status: ReservationStatus
    created_at: datetime
    expires_at: datetime
    confirmed_at: datetime | None = None
    ended_at: datetime | None = None  # cuándo dejó de estar activa
    version: int = 0  # 0 = aún sin guardar; el repositorio la sube en cada escritura

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def overdue(self, ahora: datetime) -> bool:
        return self.active and ahora >= self.expires_at

    def confirmed(self, ahora: datetime, ttl: timedelta) -> "Reservation":
        self._exigir_vigente(ahora, ReservationStatus.PENDING)
        return replace(self, status=ReservationStatus.CONFIRMED, confirmed_at=ahora, expires_at=ahora + ttl)

    def cancelled(self, ahora: datetime) -> "Reservation":
        self._exigir_vigente(ahora, *ACTIVE_STATUSES)
        return replace(self, status=ReservationStatus.CANCELLED, ended_at=ahora)

    def expired(self, ahora: datetime) -> "Reservation":
        if not self.overdue(ahora):
            raise ReservationNotActive("la reserva no está activa o aún no ha vencido")
        return replace(self, status=ReservationStatus.EXPIRED, ended_at=ahora)

    def completed(self, ahora: datetime) -> "Reservation":
        """El viaje empezó. No mira el plazo: `RideStarted` puede llegar después de que venza."""
        if self.status != ReservationStatus.CONFIRMED:
            raise ReservationNotActive("solo una reserva confirmada puede iniciar un viaje")
        return replace(self, status=ReservationStatus.COMPLETED, ended_at=ahora)

    def _exigir_vigente(self, ahora: datetime, *estados: ReservationStatus) -> None:
        if self.status not in estados:
            raise ReservationNotActive("la reserva no está en un estado que permita esta acción")
        if ahora >= self.expires_at:
            raise ReservationExpired("la reserva ha caducado")
