"""Casos de uso de Disponibilidad: aplicar eventos y responder consultas.

No sabe nada de HTTP, SQS ni DynamoDB: recibe el repositorio y el publicador por constructor.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from urbanmove_shared.ports import TOPIC_INTERACTIONS, EventPublisher

from domain.events import VehicleEvent, availability_changed, availability_searched
from domain.occupancy import ZoneLimits, ZoneOccupancy, count
from domain.state_machine import VehicleEventType
from domain.vehicle import Vehicle, apply_event, register, relocate
from ports import AvailabilityRepository

logger = logging.getLogger(__name__)


class VehicleNotFound(LookupError):
    """Disponibilidad no conoce ningún vehículo con ese id."""


class ZoneNotFound(LookupError):
    """Disponibilidad no conoce ninguna zona con ese id."""


@dataclass(frozen=True)
class ZoneParking:
    limits: ZoneLimits
    occupancy: ZoneOccupancy


class AvailabilityUseCases:
    def __init__(self, repository: AvailabilityRepository, publisher: EventPublisher) -> None:
        self._repository = repository
        self._publisher = publisher

    def apply_vehicle_event(self, event: VehicleEvent) -> None:
        """Aplica el evento una sola vez, aunque se reciba repetido.

        Si es ilegal (IllegalTransition), le faltan datos (InvalidVehicle) o choca con otro
        (ConcurrentUpdate), no se guarda nada y la excepción sale: el consumidor no confirmará
        el mensaje y SQS lo reintentará.
        """
        contexto = {
            "event_id": event.event_id,
            "event_type": event.event_type.value,
            "vehicle_id": str(event.vehicle_id),
        }
        if self._repository.was_processed(event.event_id):
            logger.info("evento repetido, ya aplicado: %s", event.event_type.value, extra=contexto)
            return
        stored = self._repository.get_vehicle(event.vehicle_id)
        before = stored.vehicle if stored else None
        after = self._next_vehicle(before, event)

        events = []
        if before is None or (before.status.state, before.zone_id) != (after.status.state, after.zone_id):
            events.append(availability_changed(before, after, event.correlation_id))
        # Se guarda aunque no haya nada que emitir: hay que recordar que el evento ya se procesó.
        self._repository.save_vehicle(
            after,
            expected_version=stored.version if stored else 0,
            processed_event_id=event.event_id,
            events=events,
        )
        logger.info(
            "evento aplicado: %s, %s -> %s",
            event.event_type.value,
            before.status.state.value if before else "sin alta",
            after.status.state.value,
            extra={**contexto, "zone_id": str(after.zone_id) if after.zone_id else None},
        )

    def apply_zone_event(self, limits: ZoneLimits, event_timestamp: str) -> None:
        """Actualiza los límites de la zona. Un evento más antiguo que el último se ignora."""
        contexto = {"zone_id": str(limits.zone_id), "capacity": limits.capacity}
        if self._repository.save_limits(limits, event_timestamp):
            logger.info("límites de zona actualizados", extra=contexto)
        else:
            logger.info("evento de zona atrasado, ignorado", extra=contexto)

    def get_vehicle(self, vehicle_id: UUID) -> Vehicle:
        stored = self._repository.get_vehicle(vehicle_id)
        if stored is None:
            raise VehicleNotFound(f"no existe el vehículo {vehicle_id}")
        return stored.vehicle

    def record_search(self, zone_id: UUID, occupancy: ZoneOccupancy) -> None:
        """Anota como demanda la búsqueda de un usuario. La API la llama después de responder,
        para que el usuario no espere a la publicación. Si falla, la búsqueda se pierde."""
        try:
            self._publisher.publish(TOPIC_INTERACTIONS, availability_searched(zone_id, occupancy))
        except Exception:  # la respuesta ya se ha enviado: solo queda anotarlo
            logger.warning("no se pudo publicar AvailabilitySearched", exc_info=True)

    def get_parking(self, zone_id: UUID) -> ZoneParking:
        """Ocupación y límites de la zona. No cuenta como demanda."""
        limits = self._repository.get_limits(zone_id)
        if limits is None:
            raise ZoneNotFound(f"no existe la zona {zone_id}")
        return ZoneParking(limits, count(zone_id, self._repository.list_by_zone(zone_id)))

    @staticmethod
    def _next_vehicle(before: Vehicle | None, event: VehicleEvent) -> Vehicle:
        if before is None:
            return register(event.vehicle_id, event.vehicle_type, event.event_type, event.zone_id)
        if event.event_type == VehicleEventType.RELOCATION_COMPLETED:
            return relocate(before, event.zone_id)
        return apply_event(before, event.event_type, task=event.task, zone_id=event.zone_id)
