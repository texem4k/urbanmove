"""Casos de uso de Reservas. Sin FastAPI, sin boto3."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import NoReturn

from services.reservations.domain.errors import (ConcurrentUpdate, Forbidden, ReservationNotActive,
                                                 ReservationNotFound, VehicleNotAvailable)
from services.reservations.domain.model import Reservation, ReservationStatus, VehicleInfo
from services.reservations.ports import ReservationRepository, Takeover, VehicleCatalog
from urbanmove_shared.envelope import Envelope, new_event
from urbanmove_shared.logging import get_logger
from urbanmove_shared.ports import TOPIC_INTERACTIONS, Actor, Clock, EventPublisher

SOURCE = "reservations"
USER = "user"
AVAILABLE = "AVAILABLE"  # estado de Disponibilidad
LISTA_MAX = 50
INTENTOS_RESERVA = 3  # si el cerrojo cambia entre leerlo y escribir, se decide otra vez con lo nuevo
logger = get_logger(__name__)


class ReservationService:
    def __init__(self, reservations: ReservationRepository, vehicles: VehicleCatalog, interactions: EventPublisher,
                 clock: Clock, ttl: timedelta) -> None:
        if ttl <= timedelta(0):
            raise ValueError("el plazo de las reservas debe ser positivo")
        self._reservations = reservations
        self._vehicles = vehicles
        self._interactions = interactions
        self._clock = clock
        self._ttl = ttl

    def create(self, actor: Actor, vehicle_id: str) -> Reservation:
        """Solo usuarios finales. El vehículo tiene que estar disponible y aparcado en una zona.

        Disponibilidad dice si lo está, pero puede ir unos instantes por detrás: la protección contra la
        doble reserva es el cerrojo del repositorio. Si el cerrojo es de una reserva ya vencida que L1 aún
        no ha marcado, se caduca aquí mismo: el vehículo está libre en cuanto vence el plazo.
        Un rechazo emite `ReservationRejected` (demanda no atendida, plan §9), sin datos del usuario.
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
        evento = self._evento("VehicleReserved", reservation, ahora)
        takeover: Takeover | None = None
        for _ in range(INTENTOS_RESERVA):
            try:
                guardada = self._reservations.create(reservation, evento, takeover)
            except VehicleNotAvailable:
                pass
            else:
                logger.info("reserva creada", extra={"reservation_id": guardada.reservation_id,
                                                     "user_ref": actor.user_ref})
                return guardada
            anterior = self._reservations.holder(vehicle.vehicle_id)
            if anterior is None:
                takeover = None  # se liberó entretanto: se vuelve a intentar ocuparlo
            elif anterior.overdue(ahora):
                caducada = anterior.expired(ahora)
                takeover = Takeover(anterior, caducada, self._evento("ReservationExpired", caducada, ahora))
            else:
                break
        self._rechazar(vehicle, "already_reserved")

    def get(self, actor: Actor, reservation_id: str) -> Reservation:
        return self._propia(actor, reservation_id)

    def list_mine(self, actor: Actor, limit: int) -> list[Reservation]:
        return self._reservations.list_by_user(actor.user_ref, max(1, min(limit, LISTA_MAX)))

    def confirm(self, actor: Actor, reservation_id: str) -> Reservation:
        before = self._propia(actor, reservation_id)
        ahora = self._clock.now()
        after = before.confirmed(ahora, self._ttl)
        return self._reservations.update(before, after, self._evento("ReservationConfirmed", after, ahora), ahora)

    def cancel(self, actor: Actor, reservation_id: str) -> None:
        """Repetirla sobre una reserva ya cancelada no falla ni emite otro evento, tampoco si llegan a la vez."""
        before = self._propia(actor, reservation_id)
        if before.status == ReservationStatus.CANCELLED:
            return
        ahora = self._clock.now()
        after = before.cancelled(ahora)
        try:
            self._reservations.update(before, after, self._evento("ReservationCancelled", after, ahora), ahora)
        except ConcurrentUpdate:
            actual = self._reservations.get(reservation_id)
            if actual is None or actual.status != ReservationStatus.CANCELLED:
                raise

    def expire_due(self, limit: int = 100, plazo: timedelta | None = None) -> int:
        """Caduca las reservas vencidas (lo llama L1 cada minuto) y devuelve cuántas.

        Cada una se vuelve a leer antes de cambiarla: si otra petición la cambió entretanto, se deja
        para la siguiente llamada. Repetirlo no caduca nada dos veces. Con `plazo`, deja de caducar en
        cuanto ha pasado ese tiempo y devuelve las que lleva: las demás, en la siguiente llamada.
        """
        ahora = self._clock.now()
        caducadas = 0
        for reservation_id in self._reservations.due(ahora, limit):
            if plazo is not None and self._clock.now() - ahora >= plazo:
                break
            before = self._reservations.get(reservation_id)
            if before is None or not before.overdue(ahora):
                continue
            after = before.expired(ahora)
            try:
                self._reservations.update(before, after, self._evento("ReservationExpired", after, ahora), ahora)
            except ConcurrentUpdate:
                continue
            caducadas += 1
        if caducadas:
            logger.info("reservas caducadas", extra={"count": caducadas})
        return caducadas

    def complete(self, reservation_id: str, vehicle_id: str, user_ref: str) -> None:
        """El viaje empezó con esta reserva (`RideStarted`). Idempotente.

        Solo si el vehículo y el usuario del viaje son los de la reserva: si no, es un error de quien emitió
        el evento y no se toca nada. Si la reserva ya no está confirmada (caducó o se canceló justo antes),
        tampoco: lo resuelve el diseño de Viajes, que pedirá la reserva a Reservas antes de empezar.
        En los dos casos queda en el log y el evento se da por procesado (reintentarlo no cambiaría nada).
        Lanza ConcurrentUpdate si choca con otra escritura: el evento se reintenta.
        """
        before = self._reservations.get(reservation_id)
        if before is None:
            logger.warning("RideStarted con una reserva que no existe", extra={"reservation_id": reservation_id})
            return
        if (before.vehicle_id, before.user_ref) != (vehicle_id, user_ref):
            logger.warning("RideStarted con un vehículo o usuario que no son los de la reserva: se ignora",
                           extra={"reservation_id": reservation_id})
            return
        if before.status == ReservationStatus.COMPLETED:
            return
        ahora = self._clock.now()
        try:
            after = before.completed(ahora)
        except ReservationNotActive:
            logger.warning("RideStarted con una reserva no confirmada: se ignora",
                           extra={"reservation_id": reservation_id, "status": before.status.value})
            return
        self._reservations.update(before, after, None, ahora)

    def _propia(self, actor: Actor, reservation_id: str) -> Reservation:
        """Si es de otro usuario, como si no existiera: así no se revela que existe."""
        reservation = self._reservations.get(reservation_id)
        if reservation is None or reservation.user_ref != actor.user_ref:
            raise ReservationNotFound("la reserva no existe")
        return reservation

    def _rechazar(self, vehicle: VehicleInfo, reason: str) -> NoReturn:
        """Publica `ReservationRejected` directamente en `interactions` (alto volumen, solo para el lake,
        plan §5): no cambia ningún estado, así que no hay transacción en la que guardarlo."""
        ahora = self._clock.now()
        datos = {"vehicle_id": vehicle.vehicle_id, "vehicle_type": vehicle.vehicle_type,
                 "zone_id": vehicle.zone_id, "vehicle_state": vehicle.state, "reason": reason}
        try:
            self._interactions.publish(TOPIC_INTERACTIONS, new_event("ReservationRejected", SOURCE, datos, ahora=ahora))
        except Exception:
            # Es un dato para la analítica: si no se puede publicar, el usuario igualmente recibe su respuesta.
            logger.exception("no se pudo publicar ReservationRejected")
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
