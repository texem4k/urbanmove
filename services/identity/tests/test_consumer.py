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
    change_id = ctx.service.reserve_email(token, "nuevo@example.com", "una-clave-larga", 1)
    ctx.bus.publish("domain", new_event("UserProfileUpdated", "profiles",
                                        {"user_ref": ref, "profile_version": 0}))  # aún sin correo
    ctx.bus.publish("domain", new_event("UserProfileUpdated", "profiles",
                                        {"user_ref": ref, "profile_version": 1, "email_change_id": change_id}))

    assert process_batch(ctx.bus, handler(ctx.service)) == 3
    ctx.service.login("nuevo@example.com", "una-clave-larga")


def test_user_profile_updated_sin_version_no_se_confirma(ctx):
    ref = ctx.service.register("ana@example.com", "una-clave-larga").user_ref
    for datos in ({}, {"profile_version": "1"}, {"profile_version": True}, {"profile_version": -1},
                  {"profile_version": 1, "email_change_id": ""}):
        ctx.bus.publish("domain", new_event("UserProfileUpdated", "profiles", {"user_ref": ref} | datos))
    assert process_batch(ctx.bus, handler(ctx.service)) == 1  # solo UserRegistered


def test_los_eventos_de_otro_origen_se_ignoran(ctx, caplog):
    account = ctx.service.register("ana@example.com", "una-clave-larga")
    ctx.bus.publish("domain", new_event("UserDeactivated", "maintenance", {"user_ref": account.user_ref}))
    ctx.bus.publish("domain", new_event("UserProfileUpdated", "trips", {"user_ref": account.user_ref,
                                                                       "profile_version": 9}))
    assert process_batch(ctx.bus, handler(ctx.service)) == 3  # se confirman: reintentarlos no cambiaría nada
    guardada = ctx.accounts.find_by_user_ref(account.user_ref)
    assert guardada.active and guardada.profile_version_seen == -1
    assert sorted(r.source for r in caplog.records if hasattr(r, "source")) == ["maintenance", "trips"]


def test_un_evento_malo_no_se_confirma_ni_bloquea_al_resto(ctx):
    account = ctx.service.register("ana@example.com", "una-clave-larga")
    malo = new_event("UserDeactivated", "profiles", {})
    ctx.bus.publish("domain", malo)
    ctx.bus.publish("domain", new_event("UserDeactivated", "profiles", {"user_ref": account.user_ref}))

    assert process_batch(ctx.bus, handler(ctx.service)) == 2
    assert not ctx.accounts.find_by_user_ref(account.user_ref).active
    ctx.bus.redeliver_unacked()
    assert [delivery.envelope.event_id for delivery in ctx.bus.poll()] == [malo.event_id]
