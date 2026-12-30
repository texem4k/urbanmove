"""Tests del consumidor de eventos."""
from services.identity.consumer import handler
from urbanmove_shared.consumer_loop import process_batch
from urbanmove_shared.envelope import new_event


def test_user_deactivated_da_de_baja_la_cuenta(ctx):
    account = ctx.service.register("ana@example.com", "una-clave-larga")
    evento = new_event("UserDeactivated", "profiles", {"user_ref": account.user_ref})
    ctx.bus.publish("domain", evento)
    ctx.bus.publish("domain", evento)  # SQS puede entregar dos veces

    assert process_batch(ctx.bus, handler(ctx.service)) == 3  # incluye UserRegistered, que se ignora
    assert not ctx.accounts.find_by_user_ref(account.user_ref).active


def test_user_profile_updated_activa_el_correo_reservado(ctx):
    ref = ctx.service.register("ana@example.com", "una-clave-larga").user_ref
    token = ctx.service.login("ana@example.com", "una-clave-larga").access_token
    ctx.service.reserve_email(token, "un-id", "nuevo@example.com", "una-clave-larga", 1)
    ctx.bus.publish("domain", new_event("UserProfileUpdated", "profiles", {"user_ref": ref}))  # sin cambio de correo
    ctx.bus.publish("domain", new_event("UserProfileUpdated", "profiles",
                                        {"user_ref": ref, "email_change_id": "un-id"}))

    assert process_batch(ctx.bus, handler(ctx.service)) == 3
    ctx.service.login("nuevo@example.com", "una-clave-larga")


def test_un_evento_malo_no_se_confirma_ni_bloquea_al_resto(ctx):
    account = ctx.service.register("ana@example.com", "una-clave-larga")
    malo = new_event("UserDeactivated", "profiles", {})
    ctx.bus.publish("domain", malo)
    ctx.bus.publish("domain", new_event("UserDeactivated", "profiles", {"user_ref": account.user_ref}))

    assert process_batch(ctx.bus, handler(ctx.service)) == 2
    assert not ctx.accounts.find_by_user_ref(account.user_ref).active
    ctx.bus.redeliver_unacked()
    assert [delivery.envelope.event_id for delivery in ctx.bus.poll()] == [malo.event_id]
