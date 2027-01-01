"""Puertos propios de Mantenimiento. Los comunes (Clock, TokenVerifier...) están en `shared/`."""
from __future__ import annotations

from typing import Protocol

from services.maintenance.domain.model import Order, OrderPage, OrderStatus, VehicleState
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.ports import Actor


class MaintenanceRepository(Protocol):
    def create_order(self, order: Order, event: Envelope) -> None:
        """Guarda la orden y su evento de forma atómica (outbox).

        Lanza OrderAlreadyOpen si el vehículo ya tiene una orden abierta, o ConcurrentUpdate si
        choca con otra escritura en curso.
        """
        ...

    def save_transition(self, order: Order, previous: Order, event: Envelope | None = None) -> None:
        """Guarda la orden cambiada y su evento, si lo hay, de forma atómica.

        Si el nuevo estado es RETURNED, libera el vehículo para una orden nueva.
        Lanza ConcurrentUpdate si el estado, la tarea o los avisos guardados ya no son los de `previous`.
        """
        ...

    def replace_order(self, closed: Order, previous: Order, replacement: Order, events: list[Envelope]) -> None:
        """Cierra una orden y abre la que la sigue, con sus eventos, de forma atómica.

        `closed` es la orden ya cerrada y `previous`, la misma antes de cerrarla. El vehículo no queda libre en
        ningún momento: pasa de una orden a la otra. Lanza ConcurrentUpdate en los mismos casos que `save_transition`.
        """
        ...

    def find_order(self, order_id: str) -> Order | None:
        """Ve siempre la última escritura."""
        ...

    def list_orders(self, status: OrderStatus | None, vehicle_id: str | None, limit: int,
                    cursor: str | None) -> OrderPage:
        """De la más reciente a la más antigua. Puede tardar un instante en reflejar una escritura."""
        ...


class VehicleStateReader(Protocol):
    """El estado de los vehículos, del que es dueña Disponibilidad."""

    def state_of(self, actor: Actor, vehicle_id: str) -> VehicleState | None:
        """None si el vehículo no existe. Lanza AvailabilityUnavailable si no se puede saber."""
        ...
