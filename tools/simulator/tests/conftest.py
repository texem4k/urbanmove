import pytest
from datetime import datetime, timezone
from tools.simulator.events import EventFactory


@pytest.fixture
def factory():
    return EventFactory(seed=42)


@pytest.fixture
def now():
    return datetime(2026, 12, 1, 8, 30, tzinfo=timezone.utc)


@pytest.fixture
def data():
    return {"zone_id": "triana", "vehicle_type": "scooter",
            "vehicle_id": "v-001", "user_ref": "u-abc"}