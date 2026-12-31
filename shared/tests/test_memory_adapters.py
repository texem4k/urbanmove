"""Tests de Clock, MetricsSink y SecretStore en memoria, y de sus builders."""
from datetime import datetime, timedelta, timezone

import pytest

from urbanmove_shared.adapters import factory
from urbanmove_shared.adapters.memory.clock import FixedClock, SystemClock
from urbanmove_shared.adapters.memory.metrics import InMemoryMetricsSink, NullMetricsSink
from urbanmove_shared.adapters.memory.secrets import InMemorySecretStore, SecretNotFound
from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.ports import Clock, MetricsSink, ProcessedEvents, SecretStore


def test_cumplen_los_puertos():
    assert isinstance(SystemClock(), Clock) and isinstance(FixedClock(), Clock)
    assert isinstance(InMemoryMetricsSink(), MetricsSink) and isinstance(NullMetricsSink(), MetricsSink)
    assert isinstance(InMemorySecretStore(), SecretStore)


def test_system_clock_con_zona():
    assert SystemClock().now().utcoffset() == timedelta(0)


def test_fixed_clock_avanza_y_valida_zona():
    c = FixedClock(datetime(2026, 5, 1, 10, tzinfo=timezone.utc))
    c.advance(timedelta(minutes=15))
    assert c.now() == datetime(2026, 5, 1, 10, 15, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        c.set(datetime(2026, 5, 1))
    with pytest.raises(ValueError):
        FixedClock(datetime(2026, 5, 1))


def test_metrics_registra_emits():
    m = InMemoryMetricsSink()
    m.emit("RidesStarted", 1, dimensions={"service": "rides"})
    m.emit("RideDuration", 12.5, unit="Seconds")
    assert m.values("RidesStarted") == [1.0]
    assert m.metrics[0].dimensions == {"service": "rides"}
    assert m.metrics[1].unit == "Seconds"


@pytest.mark.parametrize("valor", [float("nan"), float("inf"), "3", True])
def test_metrics_rechaza_valores_invalidos(valor):
    with pytest.raises(ValueError):
        InMemoryMetricsSink().emit("X", valor)


def test_secretos_no_se_filtran():
    s = InMemorySecretStore({"db/pass": "s3cr3t"})
    assert s.get("db/pass") == "s3cr3t"
    assert "s3cr3t" not in repr(s)
    with pytest.raises(SecretNotFound) as e:
        s.get("otro")
    assert "s3cr3t" not in str(e.value)


def test_factory_memory():
    factory.reset_memory_bus()
    cfg = Settings.from_env({})
    assert factory.build_metrics_sink(cfg) is factory.build_metrics_sink(cfg)
    assert isinstance(factory.build_secret_store(cfg), SecretStore)
    assert isinstance(factory.build_clock(cfg), Clock)
    factory.reset_memory_bus()
    aws = Settings.from_env({"BACKEND": "aws"})
    from urbanmove_shared.adapters.aws.emf_metrics import EmfMetricsSink
    assert isinstance(factory.build_metrics_sink(aws), EmfMetricsSink)
    with pytest.raises(NotImplementedError):
        factory.build_secret_store(aws)


def test_factory_eventos_procesados():
    factory.reset_memory_bus()
    cfg = Settings.from_env({})
    procesados = factory.build_processed_events(cfg, "um-a")
    assert isinstance(procesados, ProcessedEvents)
    assert factory.build_processed_events(cfg, "um-a") is procesados
    assert factory.build_processed_events(cfg, "um-b") is not procesados
    factory.reset_memory_bus()
    assert factory.build_processed_events(cfg, "um-a") is not procesados
    with pytest.raises(ConfigError):
        factory.build_processed_events(cfg, "")
    from urbanmove_shared.adapters.aws.dynamodb_processed_events import DynamoProcessedEvents
    assert isinstance(factory.build_processed_events(Settings.from_env({"BACKEND": "aws"}), "um-a"), DynamoProcessedEvents)
