"""Los puertos son solo contratos: se comprueba que un adaptador falso los cumple y uno incompleto no."""
from datetime import datetime, timezone

from urbanmove_shared.ports import (
    Clock, Delivery, EventConsumer, EventPublisher, MetricsSink, ObjectStore, SecretStore,
)


class Falso:
    """Cumple todos los puertos a la vez (solo para este test)."""
    def publish(self, topic, envelope): ...
    def poll(self, max_messages=10): return []
    def ack(self, delivery): ...
    def put(self, key, content): ...
    def get(self, key): return b""
    def list(self, prefix=""): return []
    def emit(self, name, value, unit="Count", dimensions=None): ...
    def now(self): return datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_un_adaptador_completo_cumple_los_puertos():
    f = Falso()
    for puerto in (EventPublisher, EventConsumer, ObjectStore, MetricsSink, Clock):
        assert isinstance(f, puerto)


def test_un_adaptador_incompleto_no_cumple():
    class Incompleto:
        def put(self, key, content): ...
    assert not isinstance(Incompleto(), ObjectStore)  # faltan get y list


def test_object_store_no_tiene_delete():
    assert not hasattr(ObjectStore, "delete")


def test_secret_store_se_distingue_por_su_metodo():
    class Secretos:
        def get(self, name): return "x"
    assert isinstance(Secretos(), SecretStore)


def test_delivery_es_inmutable():
    import pytest
    d = Delivery(envelope=None, receipt="r1")
    with pytest.raises(Exception):
        d.receipt = "otro"
