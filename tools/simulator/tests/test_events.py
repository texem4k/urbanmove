import json
from datetime import datetime, timezone, timedelta

import pytest

from tools.simulator.events import (
    EventFactory, to_json_line, topic_for, SOURCES, INTERACTION_EVENTS,
)

ENVELOPE_FIELDS = ("event_id", "event_type", "timestamp", "source",
                   "schema_version", "correlation_id", "data")


def test_envelope_has_required_fields(factory, now, data):
    e = factory.build("VehicleReserved", now, data)
    for field in ENVELOPE_FIELDS:
        assert field in e


def test_timestamp_is_utc_with_z(factory, now, data):
    e = factory.build("VehicleReserved", now, data)
    assert e["timestamp"] == "2026-12-01T08:30:00Z"


def test_timestamp_is_converted_to_utc(factory, data):
    canarias = timezone(timedelta(hours=1))
    local = datetime(2026, 12, 1, 9, 30, tzinfo=canarias)
    e = factory.build("VehicleReserved", local, data)
    assert e["timestamp"] == "2026-12-01T08:30:00Z"


def test_source_comes_from_event_type(factory, now, data):
    e = factory.build("RideFinished", now, data)
    assert e["source"] == "rides"


def test_same_seed_same_ids(now, data):
    a = EventFactory(seed=42).build("VehicleReserved", now, data)
    b = EventFactory(seed=42).build("VehicleReserved", now, data)
    assert a["event_id"] == b["event_id"]
    assert a["correlation_id"] == b["correlation_id"]


def test_different_seed_different_ids(now, data):
    a = EventFactory(seed=1).build("VehicleReserved", now, data)
    b = EventFactory(seed=2).build("VehicleReserved", now, data)
    assert a["event_id"] != b["event_id"]


def test_event_ids_are_unique_within_a_factory(factory, now, data):
    ids = {factory.build("VehicleReserved", now, data)["event_id"]
           for _ in range(1000)}
    assert len(ids) == 1000


def test_correlation_id_is_reused_when_given(factory, now, data):
    first = factory.build("VehicleReserved", now, data)
    second = factory.build("RideStarted", now, data,
                           correlation_id=first["correlation_id"])
    assert second["correlation_id"] == first["correlation_id"]
    assert second["event_id"] != first["event_id"]


def test_correlation_id_generated_when_missing(factory, now, data):
    e = factory.build("VehicleReserved", now, data)
    assert e["correlation_id"]


def test_unknown_event_type_is_rejected(factory, now, data):
    with pytest.raises(ValueError):
        factory.build("NoExisteEsteEvento", now, data)


def test_naive_timestamp_is_rejected(factory, data):
    with pytest.raises(ValueError):
        factory.build("VehicleReserved", datetime(2026, 12, 1, 8, 30), data)


@pytest.mark.parametrize("missing", ["zone_id", "vehicle_type"])
def test_missing_enriched_field_is_rejected(factory, now, data, missing):
    del data[missing]
    with pytest.raises(ValueError):
        factory.build("RideFinished", now, data)


def test_json_line_is_valid_json_and_ends_with_newline(factory, now, data):
    e = factory.build("RideFinished", now, data)
    line = to_json_line(e)
    assert line.endswith("\n")
    assert line.count("\n") == 1
    assert json.loads(line) == e


@pytest.mark.parametrize("event_type", sorted(INTERACTION_EVENTS))
def test_high_volume_events_go_to_interactions(factory, now, data, event_type):
    assert topic_for(factory.build(event_type, now, data)) == "interactions"


def test_domain_events_go_to_domain(factory, now, data):
    assert topic_for(factory.build("RideFinished", now, data)) == "domain"


def test_interaction_events_are_all_known():
    assert INTERACTION_EVENTS <= set(SOURCES)