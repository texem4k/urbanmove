"""Tests del consumidor de eventos."""
from services.profiles.consumer import handler
from urbanmove_shared.consumer_loop import process_batch
from urbanmove_shared.envelope import new_event


def test_user_registered_crea_un_perfil_vacio(ctx):
    evento = new_event("UserRegistered", "identity", {"user_ref": "ana", "role": "user"})
    ctx.bus.publish("domain", evento)
    ctx.bus.publish("domain", evento)  # SQS puede entregar dos veces

    assert process_batch(ctx.bus, handler(ctx.service)) == 2
    assert ctx.profiles.find("ana").active and ctx.profiles.find("ana").personal is None


def test_user_registered_de_otro_origen_se_ignora(ctx):
    ctx.bus.publish("domain", new_event("UserRegistered", "maintenance", {"user_ref": "ana"}))
    assert process_batch(ctx.bus, handler(ctx.service)) == 1
    assert ctx.profiles.find("ana") is None


def test_un_evento_malo_no_se_confirma_ni_bloquea_al_resto(ctx):
    malo = new_event("UserRegistered", "identity", {})
    ctx.bus.publish("domain", malo)
    ctx.bus.publish("domain", new_event("UserRegistered", "identity", {"user_ref": "ana"}))

    assert process_batch(ctx.bus, handler(ctx.service)) == 1
    ctx.bus.redeliver_unacked()
    assert [delivery.envelope.event_id for delivery in ctx.bus.poll()] == [malo.event_id]
