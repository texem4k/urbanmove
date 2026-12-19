import json
import random
import uuid
from datetime import datetime, timezone

SCHEMA_VERSION = "1.0"

# event_type -> servicio productor (tabla §3.2)
SOURCES = {
    "UserRegistered": "identity",
    "VehiclePurchased": "acquisitions",
    "VehicleRegistered": "inventory",
    "VehicleRetired": "inventory",
    "AvailabilityChanged": "availability",
    "AvailabilitySearched": "availability",
    "VehicleTelemetryReceived": "telemetry",
    "VehicleBatteryLow": "telemetry",
    "VehicleUsageThresholdReached": "telemetry",
    "VehicleReserved": "reservations",
    "ReservationConfirmed": "reservations",
    "ReservationCancelled": "reservations",
    "ReservationExpired": "reservations",
    "ReservationRejected": "reservations",
    "RideStarted": "rides",
    "RideFinished": "rides",
    "IncidentReported": "incidents",
    "IncidentResolved": "incidents",
    "MaintenanceOrderCreated": "maintenance",
    "VehicleWithdrawnForMaintenance": "maintenance",
    "MaintenanceTaskStarted": "maintenance",
    "MaintenanceCompleted": "maintenance",
    "VehicleReturnedToService": "maintenance",
    "DemandHotspotDetected": "relocation-engine",
    "RelocationOrderCreated": "relocations",
    "RelocationOrderAssigned": "relocations",
    "RelocationOrderStarted": "relocations",
    "RelocationOrderCompleted": "relocations",
}

# Tópico SNS: los de alto volumen van a "interactions"
INTERACTION_EVENTS = {
    "AvailabilitySearched",
    "VehicleTelemetryReceived",
    "ReservationRejected",
}

REQUIRED_DATA_FIELDS = ("zone_id", "vehicle_type")


class EventFactory:
    """Genera envelopes. Con la misma seed produce los mismos IDs."""

    def __init__(self, seed: int | None = None):
        self._rng = random.Random(seed)

    def new_id(self) -> str:
        return str(uuid.UUID(int=self._rng.getrandbits(128), version=4))

    def build(self, event_type: str, timestamp: datetime, data: dict,
              correlation_id: str | None = None) -> dict:
        if event_type not in SOURCES:
            raise ValueError(f"event_type desconocido: {event_type}")
        missing = [f for f in REQUIRED_DATA_FIELDS if f not in data]
        if missing:
            raise ValueError(f"{event_type}: faltan campos en data: {missing}")
        if timestamp.tzinfo is None:
            raise ValueError("timestamp debe llevar zona horaria (UTC)")

        ts = timestamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "event_id": self.new_id(),
            "event_type": event_type,
            "timestamp": ts,
            "source": SOURCES[event_type],
            "schema_version": SCHEMA_VERSION,
            "correlation_id": correlation_id or self.new_id(),
            "data": data,
        }


def topic_for(event: dict) -> str:
    return "interactions" if event["event_type"] in INTERACTION_EVENTS else "domain"


def to_json_line(event: dict) -> str:
    """Un evento por línea, con salto final (Firehose concatena sin separador)."""
    return json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"