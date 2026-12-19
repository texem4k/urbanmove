from datetime import datetime, timezone

import pytest

from urbanmove_shared.envelope import EnvelopeError, new_event
from urbanmove_shared.outbox import (build_outbox_item, is_outbox_item, read_outbox_item,
                                     type_item, untype)

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_roundtrip_item_tipado_y_lectura():
    e = new_event("RideFinished", "rides", {"ride_id": "r1"})
    item = build_outbox_item("domain", e, AHORA, ttl_dias=2)
    assert is_outbox_item(item) and item["ttl"] == int(AHORA.timestamp()) + 2 * 86400
    plano = untype(type_item(item))
    assert plano == item
    leido = read_outbox_item(plano)
    assert leido.topic == "domain" and leido.envelope == e


def test_lectura_rechaza_items_corruptos():
    e = new_event("RideFinished", "rides", {})
    item = build_outbox_item("domain", e, AHORA)
    with pytest.raises(EnvelopeError):
        read_outbox_item({**item, "topic": "x"})
    with pytest.raises(EnvelopeError):
        read_outbox_item({**item, "envelope": "{}"})
    with pytest.raises(EnvelopeError):
        untype({"a": {"BOOL": True}})


def test_ttl_y_fecha_invalidos():
    e = new_event("RideFinished", "rides", {})
    with pytest.raises(ValueError):
        build_outbox_item("domain", e, AHORA, ttl_dias=0)
    with pytest.raises(ValueError):
        build_outbox_item("domain", e, datetime(2026, 1, 1))
