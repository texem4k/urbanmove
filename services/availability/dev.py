"""Ayudas para probar el servicio en local. main.py solo las carga con BACKEND=memory.

En AWS no deben existir: `/dev/events` permitiría falsear el estado de cualquier vehículo.
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict
from urbanmove_shared.envelope import EnvelopeError, new_event
from urbanmove_shared.ports import TOPIC_DOMAIN, EventPublisher

SOURCE = "dev"

# Ids fijos, para poder copiarlos de un arranque a otro.
TRIANA = "10000000-0000-4000-8000-000000000001"
VEGUETA = "10000000-0000-4000-8000-000000000002"

# (id, nombre, capacidad, máximo por tipo)
ZONES = [(TRIANA, "Triana", 5, 3), (VEGUETA, "Vegueta", 10, 6)]

# (id, tipo, zona). Triana queda llena de bicis, pero caben patinetes.
VEHICLES = [
    ("20000000-0000-4000-8000-000000000001", "BIKE", TRIANA),
    ("20000000-0000-4000-8000-000000000002", "BIKE", TRIANA),
    ("20000000-0000-4000-8000-000000000003", "BIKE", TRIANA),
    ("30000000-0000-4000-8000-000000000001", "SCOOTER", TRIANA),
    ("20000000-0000-4000-8000-000000000004", "BIKE", VEGUETA),
    ("30000000-0000-4000-8000-000000000002", "SCOOTER", VEGUETA),
]



def _example(event_type: str, summary: str, **data: Any) -> dict[str, Any]:
    return {"summary": f"{event_type}: {summary}", "value": {"event_type": event_type, "data": data}}


_BIKE = VEHICLES[0][0]
_NEW_BIKE = "20000000-0000-4000-8000-000000000099"

# Desplegable de /docs. Los eventos de la bici van en el orden en que se pueden enviar.
EXAMPLES = {
    e["value"]["event_type"]: e
    for e in [
        _example("VehicleReserved", "un usuario la reserva", vehicle_id=_BIKE),
        _example("ReservationCancelled", "cancela la reserva", vehicle_id=_BIKE),
        _example("ReservationExpired", "caduca la reserva", vehicle_id=_BIKE),
        _example("RideStarted", "empieza el viaje (tiene que estar reservada)", vehicle_id=_BIKE),
        _example("RideFinished", "aparca en Vegueta", vehicle_id=_BIKE, zone_id=VEGUETA),
        _example("VehicleBatteryLow", "aviso de batería baja", vehicle_id=_BIKE),
        _example("VehicleWithdrawnForMaintenance", "el equipo la recoge", vehicle_id=_BIKE),
        _example("MaintenanceTaskStarted", "empieza la carga (o REPAIR, INSPECTION)",
                 vehicle_id=_BIKE, task_type="CHARGE"),
        _example("MaintenanceCompleted", "termina el trabajo", vehicle_id=_BIKE),
        _example("VehicleReturnedToService", "vuelve a la calle en Triana", vehicle_id=_BIKE, zone_id=TRIANA),
        _example("RelocationOrderCompleted", "la mueven a Vegueta", vehicle_id=_BIKE, zone_id=VEGUETA),
        _example("VehicleRetired", "baja definitiva", vehicle_id=_BIKE),
        _example("VehicleRegistered", "alta de una bici nueva en Vegueta",
                 vehicle_id=_NEW_BIKE, vehicle_type="BIKE", zone_id=VEGUETA),
        _example("ZoneCreated", "zona nueva", zone_id="10000000-0000-4000-8000-000000000099",
                 name="Guanarteme", capacity=10, active=True,
                 parking_restrictions={"max_per_vehicle_type": 6}),
        _example("ZoneUpdated", "Triana pasa a capacidad 10", zone_id=TRIANA, name="Triana",
                 capacity=10, active=True, parking_restrictions={"max_per_vehicle_type": 6}),
    ]
}


class DevEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_type: str
    data: dict[str, Any]


def add_routes(app: FastAPI, publisher: EventPublisher) -> None:
    @app.post("/dev/events", status_code=202, tags=["solo en local"])
    def publish_event(body: Annotated[DevEvent, Body(openapi_examples=EXAMPLES)]) -> dict[str, str]:
        """Mete un evento en la cola, como si lo enviara otro servicio. Se aplica en 1 segundo como
        mucho. Si es ilegal, sale en el log: la cola en memoria no lo reintenta."""
        try:
            envelope = new_event(body.event_type, SOURCE, body.data)
        except EnvelopeError as error:
            raise HTTPException(422, str(error)) from None
        publisher.publish(TOPIC_DOMAIN, envelope)
        return {"event_id": envelope.event_id, "correlation_id": envelope.correlation_id}


def publish_sample_data(publisher: EventPublisher) -> None:
    """Los datos de ejemplo entran como eventos, por el mismo camino que los reales."""
    for zone_id, name, capacity, max_per_type in ZONES:
        data = {
            "zone_id": zone_id,
            "name": name,
            "capacity": capacity,
            "active": True,
            "parking_restrictions": {"max_per_vehicle_type": max_per_type},
        }
        publisher.publish(TOPIC_DOMAIN, new_event("ZoneCreated", SOURCE, data))
    for vehicle_id, vehicle_type, zone_id in VEHICLES:
        data = {"vehicle_id": vehicle_id, "vehicle_type": vehicle_type, "zone_id": zone_id}
        publisher.publish(TOPIC_DOMAIN, new_event("VehicleRegistered", SOURCE, data))
