"""Tests del sink EMF: formato de la línea JSON y validaciones. Sin AWS."""
import io
import json
from datetime import datetime, timezone

import pytest

from urbanmove_shared.adapters.aws.emf_metrics import EmfMetricsSink
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.ports import MetricsSink


@pytest.fixture
def out():
    return io.StringIO()


@pytest.fixture
def sink(out):
    clock = FixedClock(datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
    return EmfMetricsSink("UrbanMove", clock=clock, default_dimensions={"service": "rides"}, stream=out)


def _linea(out):
    lineas = out.getvalue().splitlines()
    assert len(lineas) == 1
    return json.loads(lineas[0])


def test_cumple_el_puerto(sink):
    assert isinstance(sink, MetricsSink)


def test_formato_emf(sink, out):
    sink.emit("RideDuration", 12.5, unit="Seconds", dimensions={"zone": "centro"})
    d = _linea(out)
    assert d["_aws"]["Timestamp"] == int(datetime(2026, 1, 1, 12, tzinfo=timezone.utc).timestamp() * 1000)
    cw = d["_aws"]["CloudWatchMetrics"][0]
    assert cw["Namespace"] == "UrbanMove"
    assert cw["Dimensions"] == [["service", "zone"]]
    assert cw["Metrics"] == [{"Name": "RideDuration", "Unit": "Seconds"}]
    assert d["RideDuration"] == 12.5 and d["service"] == "rides" and d["zone"] == "centro"


def test_dimension_del_emit_pisa_la_por_defecto(sink, out):
    sink.emit("X", 1, dimensions={"service": "otro"})
    assert _linea(out)["service"] == "otro"


@pytest.mark.parametrize("kwargs", [
    {"name": "", "value": 1},
    {"name": "_aws", "value": 1},
    {"name": "X", "value": float("nan")},
    {"name": "X", "value": float("inf")},
    {"name": "X", "value": "3"},
    {"name": "X", "value": True},
    {"name": "X", "value": 1, "unit": "Furlongs"},
    {"name": "X", "value": 1, "dimensions": {"d": ""}},
    {"name": "X", "value": 1, "dimensions": {"X": "v"}},
    {"name": "X", "value": 1, "dimensions": {f"d{i}": "v" for i in range(30)}},  # 31 con la de defecto
])
def test_rechaza_invalidos_y_no_escribe(sink, out, kwargs):
    with pytest.raises(ValueError):
        sink.emit(**kwargs)
    assert out.getvalue() == ""


def test_namespace_invalido(out):
    with pytest.raises(ValueError):
        EmfMetricsSink("mal namespace!", stream=out)


def test_sin_dimensiones(out):
    EmfMetricsSink("UrbanMove", stream=out).emit("X", 1)
    assert _linea(out)["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [[]]
