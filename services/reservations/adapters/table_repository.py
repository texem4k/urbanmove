"""ReservationRepository sobre la tabla transaccional de `shared`: DynamoDB en AWS, la tabla en memoria en los tests.

| PK                   | SK          | Qué es                                                              |
| RESERVATION#<id>     | RESERVATION | La reserva                                                          |
| LOCK#<vehicle_id>    | LOCK        | Cerrojo: qué reserva ocupa el vehículo (`ACTIVE`) o que quedó libre (`RELEASED`) |

Dos índices globales, para no recorrer la tabla (los crea la infraestructura, ver docs/infra_owner_a.md):
- `reservations-by-user`: `user_ref` y `created_at`, para «mis reservas».
- `reservations-by-status`: `status` y `expires_at`, para encontrar las vencidas.
Solo las reservas tienen esos atributos, así que los índices no contienen nada más.
Los índices van unos instantes por detrás de cada escritura: quien use sus resultados para cambiar algo
vuelve a leer el ítem antes (ver `expire_due`).

OJO: `reservations-by-status` solo tiene unos pocos valores de clave, así que todas las reservas activas
caen en dos particiones del índice (`PENDING` y `CONFIRMED`). DynamoDB admite unas 1.000 escrituras por
segundo en cada una, y si el índice se satura frena también las escrituras de la tabla. A la escala del
proyecto no se llega; si hiciera falta, se repartiría la clave (`PENDING#0`..`PENDING#9`) y `due` consultaría
cada parte.

Nada se borra: un cerrojo liberado pasa a `RELEASED` y la siguiente reserva del vehículo lo reutiliza.
Las fechas se guardan en UTC con microsegundos fijos, para que ordenarlas como texto sea ordenarlas por fecha.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from services.reservations.domain.errors import ConcurrentUpdate, VehicleNotAvailable
from services.reservations.domain.model import Reservation, ReservationStatus
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.outbox import transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN, TOPIC_INTERACTIONS
from urbanmove_shared.transactions import Operation, Put, TransactionalTable, TransactionCanceled, Update

ACTIVE, RELEASED = "ACTIVE", "RELEASED"
INDEX_BY_USER = "reservations-by-user"      # user_ref (HASH), created_at (RANGE)
INDEX_BY_STATUS = "reservations-by-status"  # status (HASH), expires_at (RANGE)


def _reserva(reservation_id: str) -> tuple[str, str]:
    return f"RESERVATION#{reservation_id}", "RESERVATION"


def _cerrojo(vehicle_id: str) -> tuple[str, str]:
    return f"LOCK#{vehicle_id}", "LOCK"


def fecha(valor: datetime) -> str:
    return valor.astimezone(timezone.utc).isoformat(timespec="microseconds")


class TableReservationRepository:
    def __init__(self, table: TransactionalTable) -> None:
        self._table = table

    def get(self, reservation_id: str) -> Reservation | None:
        item = self._table.get(*_reserva(reservation_id))
        return to_reservation(item) if item else None

    def create(self, reservation: Reservation, event: Envelope) -> None:
        clave = _cerrojo(reservation.vehicle_id)
        cerrojo = self._table.get(*clave)
        ocupar: Operation
        if cerrojo is None:
            ocupar = Put({"PK": clave[0], "SK": clave[1], "reservation_id": reservation.reservation_id,
                          "status": ACTIVE}, if_not_exists=True)
        elif cerrojo["status"] == RELEASED:
            # Exigir que siga RELEASED y con la reserva anterior: de dos peticiones a la vez, solo una lo ve libre.
            ocupar = Update(*clave, {"reservation_id": reservation.reservation_id, "status": ACTIVE},
                            expect={"status": RELEASED, "reservation_id": cerrojo["reservation_id"]})
        else:
            raise VehicleNotAvailable("el vehículo ya está reservado")
        ops = [Put(reservation_item(reservation, reservation.version + 1), if_not_exists=True), ocupar]
        try:
            transact_with_event(self._table, ops, TOPIC_DOMAIN, event, reservation.created_at)
        except TransactionCanceled:
            raise VehicleNotAvailable("otra petición acaba de reservar el vehículo") from None

    def update(self, before: Reservation, after: Reservation, event: Envelope | None) -> None:
        item = reservation_item(after, before.version + 1)
        cambios = {k: v for k, v in item.items()
                   if k in ("status", "expires_at", "confirmed_at", "ended_at", "version")}
        ops: list[Operation] = [Update(*_reserva(before.reservation_id), cambios,
                                       expect={"version": before.version, "status": before.status.value})]
        if before.active and not after.active:
            ops.append(Update(*_cerrojo(before.vehicle_id), {"status": RELEASED},
                              expect={"reservation_id": before.reservation_id, "status": ACTIVE}))
        ahora = after.ended_at or after.confirmed_at or after.created_at
        try:
            if event is None:
                self._table.transact_write(ops)
            else:
                transact_with_event(self._table, ops, TOPIC_DOMAIN, event, ahora)
        except TransactionCanceled:
            raise ConcurrentUpdate("la reserva cambió mientras se procesaba la petición; repítela") from None

    def record_rejection(self, event: Envelope, ahora: datetime) -> None:
        # Alto volumen y solo para el lake: va al topic `interactions` (plan §5).
        transact_with_event(self._table, [], TOPIC_INTERACTIONS, event, ahora)

    def list_by_user(self, user_ref: str, limit: int) -> list[Reservation]:
        items = self._table.query(("user_ref", user_ref), "created_at", index=INDEX_BY_USER, limit=limit,
                                  descending=True)
        return [to_reservation(item) for item in items]

    def due(self, ahora: datetime, limit: int) -> list[str]:
        ids: list[str] = []
        for status in (ReservationStatus.PENDING, ReservationStatus.CONFIRMED):
            if len(ids) < limit:
                items = self._table.query(("status", status.value), "expires_at", index=INDEX_BY_STATUS,
                                          up_to=fecha(ahora), limit=limit - len(ids))
                ids += [item["reservation_id"] for item in items]
        return ids


def reservation_item(reservation: Reservation, version: int) -> dict[str, Any]:
    pk, sk = _reserva(reservation.reservation_id)
    item: dict[str, Any] = {
        "PK": pk, "SK": sk, "reservation_id": reservation.reservation_id, "user_ref": reservation.user_ref,
        "vehicle_id": reservation.vehicle_id, "vehicle_type": reservation.vehicle_type,
        "zone_id": reservation.zone_id, "status": reservation.status.value,
        "created_at": fecha(reservation.created_at), "expires_at": fecha(reservation.expires_at),
        "version": version,
    }
    # Solo cuando tienen valor: la tabla no guarda nulos.
    if reservation.confirmed_at is not None:
        item["confirmed_at"] = fecha(reservation.confirmed_at)
    if reservation.ended_at is not None:
        item["ended_at"] = fecha(reservation.ended_at)
    return item


def to_reservation(item: dict[str, Any]) -> Reservation:
    def opcional(nombre: str) -> datetime | None:
        return datetime.fromisoformat(item[nombre]) if nombre in item else None

    return Reservation(
        reservation_id=item["reservation_id"], user_ref=item["user_ref"], vehicle_id=item["vehicle_id"],
        vehicle_type=item["vehicle_type"], zone_id=item["zone_id"], status=ReservationStatus(item["status"]),
        created_at=datetime.fromisoformat(item["created_at"]), expires_at=datetime.fromisoformat(item["expires_at"]),
        confirmed_at=opcional("confirmed_at"), ended_at=opcional("ended_at"), version=item["version"],
    )
