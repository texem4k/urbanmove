"""Casos de uso de Reservas. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from services.reservations.domain.errors import (ConcurrentUpdate, Forbidden, ReservationNotActive,
                                                 ReservationNotFound, VehicleNotAvailable)
from services.reservations.domain.model import Reservation, ReservationStatus, VehicleInfo
from services.reservations.ports import ReservationRepository, VehicleCatalog
from urbanmove_shared.envelope import Envelope, new_event
from urbanmove_shared.logging import get_logger
from urbanmove_shared.ports import Actor, Clock

SOURCE = "reservations"
USER = "user"
AVAILABLE = "AVAILABLE"  # estado de Disponibilidad
LISTA_MAX = 50
logger = get_logger(__name__)


class ReservationService:
    def __init__(self, reservations: ReservationRepository, vehicles: VehicleCatalog, clock: Clock,
                 ttl: timedelta) -> None:
        if ttl <= timedelta(0):
            raise ValueError("el plazo de las reservas debe ser positivo")
        self._reservations = reservations
        self._vehicles = vehicles
        self._clock = clock
        self._ttl = ttl

    def create(self, actor: Actor, vehicle_id: str) -> Reservation:
        """Solo usuarios finales. El vehículo tiene que estar disponible y aparcado en una zona.

        Disponibilidad dice si lo está, pero puede ir unos instantes por detrás: la protección contra la
        doble reserva es el cerrojo del repositorio. Un rechazo emite `ReservationRejected` (demanda no
        atendida, plan §9), sin datos del usuario.
        """
        if actor.role != USER:
            raise Forbidden("solo los usuarios pueden reservar")
        vehicle = self._vehicles.get(vehicle_id)
        if vehicle.state != AVAILABLE or vehicle.zone_id is None:
            self._rechazar(vehicle, "vehicle_not_available")
        ahora = self._clock.now()
        reservation = Reservation(
            reservation_id=str(uuid.uuid4()), user_ref=actor.user_ref, vehicle_id=vehicle.vehicle_id,
            vehicle_type=vehicle.vehicle_type, zone_id=vehicle.zone_id, status=ReservationStatus.PENDING,
            created_at=ahora, expires_at=ahora + self._ttl,
        )
        try:
            self._reservations.create(reservation, self._evento("VehicleReserved", reservation, ahora))
        except VehicleNotAvailable:
            self._rechazar(vehicle, "already_reserved")
        logger.info("reserva creada", extra={"reservation_id": reservation.reservation_id,
                                             "user_ref": actor.user_ref})
        return reservation

    def get(self, actor: Actor, reservation_id: str) -> Reservation:
        return self._propia(actor, reservation_id)

    def list_mine(self, actor: Actor, limit: int) -> list[Reservation]:
        return self._reservations.list_by_user(actor.user_ref, max(1, min(limit, LISTA_MAX)))

    def confirm(self, actor: Actor, reservation_id: str) -> Reservation:
        before = self._propia(actor, reservation_id)
        ahora = self._clock.now()
        after = before.confirmed(ahora, self._ttl)
        self._reservations.update(before, after, self._evento("ReservationConfirmed", after, ahora))
        return after

    def cancel(self, actor: Actor, reservation_id: str) -> None:
        """Repetirla sobre una reserva ya cancelada no falla ni emite otro evento."""
        before = self._propia(actor, reservation_id)
        if before.status == ReservationStatus.CANCELLED:
            return
        ahora = self._clock.now()
        after = before.cancelled(ahora)
        self._reservations.update(before, after, self._evento("ReservationCancelled", after, ahora))

    def expire_due(self, limit: int = 100) -> int:
        """Caduca las reservas vencidas (lo llama L1 cada minuto) y devuelve cuántas.

        Cada una se vuelve a leer antes de cambiarla: si otra petición la cambió entretanto, se deja
        para la siguiente llamada. Repetirlo no caduca nada dos veces.
        """
        ahora = self._clock.now()
        caducadas = 0
        for reservation_id in self._reservations.due(ahora, limit):
            before = self._reservations.get(reservation_id)
            if before is None or not before.overdue(ahora):
                continue
            after = before.expired(ahora)
            try:
                self._reservations.update(before, after, self._evento("ReservationExpired", after, ahora))
            except ConcurrentUpdate:
                continue
            caducadas += 1
        if caducadas:
            logger.info("reservas caducadas", extra={"count": caducadas})
        return caducadas

    def complete(self, reservation_id: str) -> None:
        """El viaje empezó con esta reserva (`RideStarted`). Idempotente.

        Si la reserva ya no está confirmada (caducó o se canceló justo antes), no se toca y queda en el
        log: lo resuelve el diseño de Viajes, que pedirá la reserva a Reservas antes de empezar.
        Lanza ConcurrentUpdate si choca con otra escritura: el evento se reintenta.
        """
        before = self._reservations.get(reservation_id)
        if before is None or before.status == ReservationStatus.COMPLETED:
            if before is None:
                logger.warning("RideStarted con una reserva que no existe", extra={"reservation_id": reservation_id})
            return
        ahora = self._clock.now()
        try:
            after = before.completed(ahora)
        except ReservationNotActive:
            logger.warning("RideStarted con una reserva no confirmada: se ignora",
                           extra={"reservation_id": reservation_id, "status": before.status.value})
            return
        self._reservations.update(before, after, None)

    def _propia(self, actor: Actor, reservation_id: str) -> Reservation:
        """Si es de otro usuario, como si no existiera: así no se revela que existe."""
        reservation = self._reservations.get(reservation_id)
        if reservation is None or reservation.user_ref != actor.user_ref:
            raise ReservationNotFound("la reserva no existe")
        return reservation

    def _rechazar(self, vehicle: VehicleInfo, reason: str):
        ahora = self._clock.now()
        datos = {"vehicle_id": vehicle.vehicle_id, "vehicle_type": vehicle.vehicle_type,
                 "zone_id": vehicle.zone_id, "vehicle_state": vehicle.state, "reason": reason}
        try:
            self._reservations.record_rejection(new_event("ReservationRejected", SOURCE, datos, ahora=ahora), ahora)
        except Exception:
            # Es un dato para la analítica: si no se puede guardar, el usuario igualmente recibe su respuesta.
            logger.exception("no se pudo guardar ReservationRejected")
        raise VehicleNotAvailable("el vehículo no está disponible")

    @staticmethod
    def _evento(tipo: str, reservation: Reservation, ahora: datetime) -> Envelope:
        """Enriquecido con tipo y zona (plan §3.3): la analítica no consulta tablas operacionales."""
        datos = {"reservation_id": reservation.reservation_id, "vehicle_id": reservation.vehicle_id,
                 "vehicle_type": reservation.vehicle_type, "zone_id": reservation.zone_id,
                 "user_ref": reservation.user_ref}
        if reservation.active:
            datos["expires_at"] = _fecha_evento(reservation.expires_at)
        return new_event(tipo, SOURCE, datos, ahora=ahora)


def _fecha_evento(fecha: datetime) -> str:
    """El mismo formato que el `timestamp` de los eventos."""
    return fecha.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
