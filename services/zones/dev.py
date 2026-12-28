"""Zonas de ejemplo para probar en local. main.py solo las carga con BACKEND=memory.

Tienen los mismos ids y capacidades que las de services/availability/dev.py. En local los eventos
no viajan de un servicio a otro, así que es la forma de que los dos conozcan las mismas zonas.
"""
from __future__ import annotations

from uuid import UUID

from domain.zone import OperatingArea, Zone
from ports import ZoneRepository

TRIANA = UUID("10000000-0000-4000-8000-000000000001")
VEGUETA = UUID("10000000-0000-4000-8000-000000000002")

# Coordenadas aproximadas, solo de ejemplo.
SAMPLE_ZONES = [
    Zone(id=TRIANA, name="Triana", capacity=5, active=True, operating_area=OperatingArea(-15.415, 28.106, 400)),
    Zone(id=VEGUETA, name="Vegueta", capacity=10, active=True, operating_area=OperatingArea(-15.415, 28.100, 400)),
]


def save_sample_zones(repository: ZoneRepository) -> None:
    for zone in SAMPLE_ZONES:
        repository.save(zone, [], expected_version=0)
