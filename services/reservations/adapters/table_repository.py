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
Si el cerrojo es de una reserva vencida que L1 aún no ha marcado, `create` la caduca en la misma transacción
(`Takeover`): así el vehículo queda libre en cuanto vence, sin esperar a L1.
Las fechas se guardan en UTC con microsegundos fijos, para que ordenarlas como texto sea ordenarlas por fecha.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from services.reservations.domain.errors import ConcurrentUpdate, VehicleNotAvailable
from services.reservations.domain.model import Reservation, ReservationStatus
from urbanmove_shared.envelope import Envelope
from services.reservations.ports import Takeover
from urbanmove_shared.outbox import build_outbox_item, transact_with_event
from urbanmove_shared.ports import TOPIC_DOMAIN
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

    def holder(self, vehicle_id: str) -> Reservation | None:
        cerrojo = self._table.get(*_cerrojo(vehicle_id))
        if cerrojo is None or cerrojo["status"] != ACTIVE:
            return None
        return self.get(cerrojo["reservation_id"])

    def create(self, reservation: Reservation, event: Envelope, takeover: Takeover | None = None) -> Reservation:
        clave = _cerrojo(reservation.vehicle_id)
        nuevo = {"reservation_id": reservation.reservation_id, "status": ACTIVE}
        ops: list[Operation] = []
        eventos = [event]
        if takeover is not None:
            # La reserva anterior venció sin que L1 la marcara: se caduca aquí y el cerrojo pasa a la nueva.
            ops.append(self._transicion(takeover.before, takeover.after))
            ocupar: Operation = Update(*clave, nuevo,
                                       expect={"reservation_id": takeover.before.reservation_id, "status": ACTIVE})
            eventos.insert(0, takeover.event)
        else:
            cerrojo = self._table.get(*clave)
            if cerrojo is None:
                ocupar = Put({"PK": clave[0], "SK": clave[1], **nuevo}, if_not_exists=True)
            elif cerrojo["status"] == RELEASED:
                # Con el `reservation_id` anterior, y no solo RELEASED: si entre la lectura y la escritura otra
                # petición lo ocupó y se liberó de nuevo (A-B-A), el cerrojo ya es de otra reserva y esta falla.
                ocupar = Update(*clave, nuevo, expect={"status": RELEASED, "reservation_id": cerrojo["reservation_id"]})
            else:
                raise VehicleNotAvailable("el vehículo ya está reservado")
        guardada = replace(reservation, version=reservation.version + 1)
        ops += [Put(reservation_item(guardada), if_not_exists=True), ocupar]
        ops += [Put(build_outbox_item(TOPIC_DOMAIN, e, reservation.created_at)) for e in eventos]
        try:
            self._table.transact_write(ops)
        except TransactionCanceled:
            raise VehicleNotAvailable("otra petición acaba de reservar el vehículo") from None
        return guardada

    def update(self, before: Reservation, after: Reservation, event: Envelope | None,
               ahora: datetime) -> Reservation:
        ops = [self._transicion(before, after)]
        if before.active and not after.active:
            ops.append(Update(*_cerrojo(before.vehicle_id), {"status": RELEASED},
                              expect={"reservation_id": before.reservation_id, "status": ACTIVE}))
        try:
            if event is None:
                self._table.transact_write(ops)
            else:
                transact_with_event(self._table, ops, TOPIC_DOMAIN, event, ahora)
        except TransactionCanceled:
            raise ConcurrentUpdate("la reserva cambió mientras se procesaba la petición; repítela") from None
        return replace(after, version=before.version + 1)

    @staticmethod
    def _transicion(before: Reservation, after: Reservation) -> Update:
        """Solo si la guardada sigue siendo `before`: la misma versión y el mismo estado."""
        item = reservation_item(replace(after, version=before.version + 1))
        cambios = {k: v for k, v in item.items()
                   if k in ("status", "expires_at", "confirmed_at", "ended_at", "version")}
        return Update(*_reserva(before.reservation_id), cambios,
                      expect={"version": before.version, "status": before.status.value})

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


def reservation_item(reservation: Reservation) -> dict[str, Any]:
    pk, sk = _reserva(reservation.reservation_id)
    item: dict[str, Any] = {
        "PK": pk, "SK": sk, "reservation_id": reservation.reservation_id, "user_ref": reservation.user_ref,
        "vehicle_id": reservation.vehicle_id, "vehicle_type": reservation.vehicle_type,
        "zone_id": reservation.zone_id, "status": reservation.status.value,
        "created_at": fecha(reservation.created_at), "expires_at": fecha(reservation.expires_at),
        "version": reservation.version,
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
