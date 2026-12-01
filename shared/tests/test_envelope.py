"""Tests de envelope.py: sin AWS ni red."""
from datetime import datetime, timezone

import pytest

from urbanmove_shared.envelope import Envelope, EnvelopeError, new_event
from urbanmove_shared.logging import set_correlation_id

VALIDO = {
    "event_id": "6f1c1e0e-5a5e-4c3a-9a53-1d9d3a1b2c3d",
    "event_type": "RideFinished",
    "timestamp": "2026-11-20T13:30:00Z",
    "source": "rides",
    "schema_version": "1.0",
    "correlation_id": "0b8f2c4a-7d1e-4f60-8a92-3c5d6e7f8a9b",
    "data": {"ride_id": "r1", "user_ref": "u-abc"},
}


def test_ida_y_vuelta_json():
    e = Envelope.from_dict(VALIDO)
    assert Envelope.from_json(e.to_json()) == e


def test_lector_tolerante_ignora_campos_desconocidos():
    e = Envelope.from_dict({**VALIDO, "campo_nuevo": 1, "schema_version": "1.7"})
    assert e.event_type == "RideFinished"
    assert not hasattr(e, "campo_nuevo")


@pytest.mark.parametrize("campo", list(VALIDO))
def test_falta_un_campo_obligatorio(campo):
    malo = {k: v for k, v in VALIDO.items() if k != campo}
    with pytest.raises(EnvelopeError):
        Envelope.from_dict(malo)


@pytest.mark.parametrize("cambio", [
    {"event_id": "no-es-uuid"},
    {"correlation_id": "{0b8f2c4a-7d1e-4f60-8a92-3c5d6e7f8a9b}"},
    {"timestamp": "20/11/2026"},
    {"timestamp": "2026-11-20T13:30:00+01:00"},
    {"schema_version": "2.0"},
    {"schema_version": "uno"},
    {"event_type": "ride_finished"},
    {"data": [1, 2]},
])
def test_valores_invalidos(cambio):
    with pytest.raises(EnvelopeError):
        Envelope.from_dict({**VALIDO, **cambio})


def test_json_roto_y_no_objeto():
    with pytest.raises(EnvelopeError):
        Envelope.from_json("{no es json")
    with pytest.raises(EnvelopeError):
        Envelope.from_json("[1, 2]")


def test_el_error_no_filtra_datos():
    with pytest.raises(EnvelopeError) as e:
        Envelope.from_dict({**VALIDO, "event_id": "ana@x.com"})
    assert "ana@x.com" not in str(e.value)


def test_new_event_hereda_correlation_id_y_fecha():
    set_correlation_id("0b8f2c4a-7d1e-4f60-8a92-3c5d6e7f8a9b")
    e = new_event("RideStarted", "rides", {"ride_id": "r1"},
                  ahora=datetime(2026, 11, 20, 13, 30, 5, 999, tzinfo=timezone.utc))
    assert e.correlation_id == "0b8f2c4a-7d1e-4f60-8a92-3c5d6e7f8a9b"
    assert e.timestamp == "2026-11-20T13:30:05Z"
    assert e.schema_version == "1.0"


def test_new_event_valida_lo_que_crea():
    with pytest.raises(EnvelopeError):
        new_event("mal_tipo", "rides", {})
    with pytest.raises(EnvelopeError):
        new_event("RideStarted", "rides", {"x": object()}).to_json()
