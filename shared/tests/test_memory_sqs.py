"""Tests del bus de eventos en memoria (publisher + consumer). No usan AWS ni boto3."""
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import EventConsumer, EventPublisher


def _evento(n=1):
    return new_event("RideFinished", "rides", {"ride_id": f"r{n}"})


def test_cumple_protocolos(bus):
    assert isinstance(bus, EventConsumer)
    assert isinstance(bus, EventPublisher)


def test_publish_y_poll_en_orden(bus):
    e1, e2 = _evento(1), _evento(2)
    bus.publish("domain", e1); bus.publish("domain", e2)
    assert [d.envelope for d in bus.poll()] == [e1, e2]
    assert bus.published == [("domain", e1), ("domain", e2)]


def test_poll_respeta_max_messages(bus):
    for i in range(3):
        bus.publish("domain", _evento(i))
    assert len(bus.poll(2)) == 2
    assert len(bus.poll(2)) == 1
    assert bus.poll() == []


def test_sin_ack_se_reentrega(bus):
    bus.publish("domain", _evento())
    [d] = bus.poll()
    bus.redeliver_unacked()
    assert bus.poll()[0].envelope.event_id == d.envelope.event_id


def test_con_ack_no_se_reentrega(bus):
    bus.publish("domain", _evento())
    [d] = bus.poll()
    bus.ack(d)
    bus.redeliver_unacked()
    assert bus.poll() == []


def test_ack_repetido_es_inocuo(bus):
    bus.publish("domain", _evento())
    [d] = bus.poll()
    bus.ack(d); bus.ack(d)
