"""Casos de uso de Zonas: crear, actualizar y dar de baja.

`ZoneUseCases` orquesta: carga la zona, aplica el cambio (la `Zone` valida sus
invariantes al construirse), crea el evento y guarda todo junto con `save`.
No sabe nada de HTTP ni de DynamoDB: recibe el repositorio por constructor.
"""
from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from domain.events import zone_created, zone_updated
from domain.zone import Zone, ZoneInactive, ZoneNotFound
from ports import ZoneRepository


class ZoneUseCases:
    def __init__(self, repository: ZoneRepository) -> None:
        self._repository = repository

    def create_zone(self, name: str, capacity: int) -> Zone:
        # TODO añadir parking_restrictions y operating_area cuando se modelen.
        zone = Zone(name=name, capacity=capacity, active=True)
        self._repository.save(zone, [zone_created(zone)])
        return zone

    def update_zone(self, zone_id: UUID, *, name: str | None = None, capacity: int | None = None) -> Zone:
        """Cambia solo los campos indicados. Si nada cambia, no guarda ni emite evento."""
        # TODO añadir parking_restrictions y operating_area cuando se modelen.
        zone = self._load(zone_id)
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
        self._repository.save(updated, [zone_updated(updated)])
        return updated

    def deactivate_zone(self, zone_id: UUID) -> Zone:
        """Da de baja la zona (plan: tablas operacionales con borrado lógico): active=False.

        Se emite ZoneUpdated con active=False para que los consumidores la desactiven.
        Desactivar una zona ya inactiva no hace nada (idempotente).
        """
        zone = self._load(zone_id)
        if not zone.active:
            return zone
        deactivated = replace(zone, active=False)
        self._repository.save(deactivated, [zone_updated(deactivated)])
        return deactivated

    def _load(self, zone_id: UUID) -> Zone:
        zone = self._repository.get(zone_id)
        if zone is None:
            raise ZoneNotFound(f"no existe la zona {zone_id}")
        return zone
