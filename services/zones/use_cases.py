"""Casos de uso de Zonas: crear, actualizar y dar de baja.

`ZoneUseCases` orquesta: carga la zona, aplica el cambio (la `Zone` valida sus
invariantes al construirse), crea el evento y guarda todo junto con `save`.
No sabe nada de HTTP ni de DynamoDB: recibe el repositorio y la consulta de
ocupación por constructor.

Al guardar se pasa la versión cargada: si otra petición ha cambiado la zona entre
medias, `save` lanza ConcurrentUpdate y no se pisa su cambio.
"""
from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from domain.events import zone_created, zone_updated
from domain.zone import CapacityBelowOccupancy, OperatingArea, Zone, ZoneInactive, ZoneNotFound
from ports import ParkingOccupancy, StoredZone, ZoneRepository


class ZoneUseCases:
    def __init__(self, repository: ZoneRepository, occupancy: ParkingOccupancy) -> None:
        self._repository = repository
        self._occupancy = occupancy

    def create_zone(self, name: str, capacity: int, operating_area: OperatingArea) -> Zone:
        zone = Zone(name=name, capacity=capacity, active=True, operating_area=operating_area)
        self._repository.save(zone, [zone_created(zone)], expected_version=0)
        return zone

    def update_zone(self, zone_id: UUID, *, name: str | None = None, capacity: int | None = None) -> Zone:
        """Cambia solo los campos indicados. Si nada cambia, no guarda ni emite evento.

        El área de operación no se puede cambiar: para moverla, baja y zona nueva.
        Si la capacidad baja, se consulta lo aparcado y se rechaza el cambio si no cabe.
        """
        stored = self._load(zone_id)
        zone = stored.zone
        if not zone.active:
            raise ZoneInactive(f"la zona {zone_id} está dada de baja")

        changes = {}
        if name is not None:
            changes["name"] = name
        if capacity is not None:
            changes["capacity"] = capacity
        updated = replace(zone, **changes)  # replace vuelve a pasar por __post_init__

        if updated == zone:
            return zone
        if updated.capacity < zone.capacity:
            self._check_fits(updated)
        self._repository.save(updated, [zone_updated(updated)], expected_version=stored.version)
        return updated

    def deactivate_zone(self, zone_id: UUID) -> Zone:
        """Da de baja la zona (plan: tablas operacionales con borrado lógico): active=False.

        Se emite ZoneUpdated con active=False para que los consumidores la desactiven.
        Desactivar una zona ya inactiva no hace nada (idempotente).
        """
        stored = self._load(zone_id)
        zone = stored.zone
        if not zone.active:
            return zone
        deactivated = replace(zone, active=False)
        self._repository.save(deactivated, [zone_updated(deactivated)], expected_version=stored.version)
        return deactivated

    def _check_fits(self, zone: Zone) -> None:
        """Lanza CapacityBelowOccupancy si lo aparcado no cabe con la capacidad de `zone`.
        Si la ocupación no se puede consultar, OccupancyUnavailable sale tal cual."""
        parked = self._occupancy.parked_by_type(zone.id)
        motivos = zone.parking_restrictions.violations(parked)
        if motivos:
            raise CapacityBelowOccupancy("; ".join(motivos))

    def _load(self, zone_id: UUID) -> StoredZone:
        stored = self._repository.get(zone_id)
        if stored is None:
            raise ZoneNotFound(f"no existe la zona {zone_id}")
        return stored
