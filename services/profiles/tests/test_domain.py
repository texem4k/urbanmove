"""Tests de los casos de uso, sin HTTP."""
import logging
from dataclasses import replace
from datetime import timedelta

import pytest

from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, Forbidden, IdentityUnavailable,
                                             InvalidProfile, ProfileDeactivated, ProfileNotFound, RecentLoginRequired)
from services.profiles.domain.model import PersonalData
from urbanmove_shared.adapters.memory.clock import FixedClock
from urbanmove_shared.logging import JsonFormatter
from urbanmove_shared.ports import Actor

AHORA = FixedClock().now()
ANA = Actor("ana", "user", AHORA)
ADMIN = Actor("jefa", "admin", AHORA)
DATOS = PersonalData("Ana Pérez", "ana@example.com", "+34600111222")


def test_actualizar_emite_los_campos_pero_no_los_valores(ctx):
    ctx.service.create_empty("ana")
    ctx.service.update(ANA, "ana", DATOS)
    [(topic, evento)] = ctx.bus.published
    assert (topic, evento.event_type, evento.source) == ("domain", "UserProfileUpdated", "profiles")
    assert evento.data == {"user_ref": "ana", "updated_fields": ["full_name", "email", "phone"],
                           "profile_version": 1, "email_change_id": "cambio-0"}

    # Aunque no cambie el correo, el evento dice cuál está vigente y qué versión se editó.
    ctx.service.update(ANA, "ana", replace(DATOS, phone=None))
    assert ctx.bus.published[-1][1].data == {"user_ref": "ana", "updated_fields": ["phone"],
                                             "profile_version": 2, "email_change_id": "cambio-0"}
    assert ctx.profiles.find("ana").email_change_id == "cambio-0"


@pytest.mark.parametrize("telefono", [None, "", "   "])
def test_sin_telefono_es_lo_mismo_de_cualquier_forma(ctx, telefono):
    assert ctx.service.update(ANA, "ana", replace(DATOS, phone=telefono)).personal.phone is None


def test_nombres_con_tildes_validos(ctx):
    for nombre in ("Zoë", "Nguyễn", "J\u030cose"):  # dos marcas seguidas sí valen (p. ej. vietnamita)
        ctx.service.update(ANA, "ana", replace(DATOS, full_name=nombre))


def test_actualizar_sin_cambios_no_emite(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.update(ANA, "ana", PersonalData("  Ana   Pérez ", "ANA@example.com", "+34 600-111-222"))
    assert len(ctx.bus.published) == 1


def test_los_datos_pueden_llegar_antes_que_el_evento_de_alta(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.create_empty("ana")
    assert ctx.service.get(ANA, "ana").personal == DATOS


@pytest.mark.parametrize("cambio", [
    {"full_name": "  "}, {"full_name": "x" * 101}, {"email": "mal"}, {"phone": "no-es-telefono"}, {"phone": "123"},
    {"phone": "---"}, {"full_name": "\u200b"}, {"full_name": "Ana\x00"},
    {"phone": "600111222 ext 5"}, {"email": "a@example.com otra@example.com"}, {"email": "a\u200b@example.com"},
    {"full_name": "Ana\u200bPérez"}, {"full_name": "Ana\u202e"}, {"full_name": "Zx\u0301\u0301\u0301lgo"},
])
def test_datos_invalidos(ctx, cambio):
    with pytest.raises(InvalidProfile):
        ctx.service.update(ANA, "ana", replace(DATOS, **cambio))


def test_la_baja_marca_el_perfil_sin_borrar_nada(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    antes = ctx.profiles.find("ana")
    ctx.service.deactivate(ANA, "ana")
    despues = ctx.profiles.find("ana")
    assert despues == replace(antes, active=False, deactivated_at=AHORA, version=antes.version + 1)
    assert despues.personal == DATOS

    ctx.service.deactivate(ANA, "ana")
    assert [e.event_type for _, e in ctx.bus.published] == ["UserProfileUpdated", "UserDeactivated"]
    assert ctx.bus.published[-1][1].data == {"user_ref": "ana"}

    # Los datos siguen guardados, pero ya nadie los ve ni los cambia.
    for actor in (ANA, ADMIN):
        with pytest.raises(ProfileDeactivated):
            ctx.service.get(actor, "ana")
    with pytest.raises(ProfileDeactivated):
        ctx.service.update(ANA, "ana", DATOS)
    ctx.service.create_empty("ana")  # un UserRegistered repetido tampoco la deshace
    assert ctx.profiles.find("ana") == despues


def test_la_baja_exige_un_login_reciente(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.clock.advance(timedelta(minutes=5, seconds=1))
    for actor in (ANA, ADMIN):
        with pytest.raises(RecentLoginRequired):
            ctx.service.deactivate(actor, "ana")
    assert ctx.profiles.find("ana").active
    ctx.service.deactivate(replace(ANA, auth_time=ctx.clock.now() - timedelta(minutes=5)), "ana")
    assert not ctx.profiles.find("ana").active


def test_actualizar_cambia_la_fecha(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.clock.advance(timedelta(hours=1))
    profile = ctx.service.update(ANA, "ana", replace(DATOS, phone=None))
    assert (profile.created_at, profile.updated_at) == (AHORA, AHORA + timedelta(hours=1))


def test_una_edicion_simultanea_no_deshace_la_baja(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    leido = ctx.profiles.find("ana")
    ctx.service.deactivate(ANA, "ana")
    with pytest.raises(ConcurrentUpdate):
        ctx.profiles.save(leido.with_personal(DATOS, ctx.clock.now(), None))
    assert not ctx.profiles.find("ana").active


def test_el_correo_se_reserva_y_el_evento_lo_confirma(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.update(ANA, "ana", replace(DATOS, email="nuevo@example.com"), "mi-clave")
    assert [llamada[1:] for llamada in ctx.login_email.calls] == [
        ("ana@example.com", None, 0), ("nuevo@example.com", "mi-clave", 1)]
    confirmados = [(evento.data["profile_version"], evento.data["email_change_id"]) for _, evento in ctx.bus.published]
    assert confirmados == [(0, "cambio-0"), (1, "cambio-1")]
    assert ctx.profiles.find("ana").email_change_id == "cambio-1"
    assert "example.com" not in "".join(evento.to_json() for _, evento in ctx.bus.published)


@pytest.mark.parametrize("error", [EmailUnavailable, IdentityUnavailable])
def test_si_identidad_no_acepta_el_correo_no_se_guarda_nada(ctx, error):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.login_email.error = error("no")
    with pytest.raises(error):
        ctx.service.update(ANA, "ana", PersonalData("Otra", "nuevo@example.com"))
    assert ctx.service.get(ANA, "ana").personal == DATOS and len(ctx.bus.published) == 1
    # El resto del perfil no depende de Identidad.
    ctx.service.update(ANA, "ana", replace(DATOS, phone=None))


def test_permisos(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    for intruso in (Actor("eva", "user", AHORA), Actor("leo", "maintenance", AHORA)):
        with pytest.raises(Forbidden):
            ctx.service.get(intruso, "ana")
        with pytest.raises(Forbidden):
            ctx.service.deactivate(intruso, "ana")
    with pytest.raises(Forbidden):
        ctx.service.update(ADMIN, "ana", DATOS)  # ni siquiera admin edita datos ajenos
    assert ctx.service.get(ADMIN, "ana").personal == DATOS
    ctx.service.deactivate(ADMIN, "ana")


def test_la_auditoria_no_depende_del_nivel_de_log(ctx, caplog, monkeypatch):
    # Como LOG_LEVEL=WARNING: `configure_logging` fija el nivel del logger raíz, no el de los handlers.
    monkeypatch.setattr(logging.getLogger(), "level", logging.WARNING)
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.get(ADMIN, "ana")
    assert [r.result for r in caplog.records if getattr(r, "audit", False)] == ["ok"]


def test_perfil_inexistente(ctx):
    with pytest.raises(ProfileNotFound):
        ctx.service.get(ANA, "ana")
    with pytest.raises(ProfileNotFound):
        ctx.service.deactivate(ADMIN, "ana")


def test_el_usuario_puede_darse_de_baja_antes_de_que_llegue_el_alta(ctx):
    ctx.service.deactivate(ANA, "ana")
    ctx.service.create_empty("ana")
    assert [evento.event_type for _, evento in ctx.bus.published] == ["UserDeactivated"]
    assert not ctx.profiles.find("ana").active


def test_la_baja_no_depende_de_ediciones_simultaneas(ctx, monkeypatch):
    ctx.service.update(ANA, "ana", DATOS)
    find, lecturas = ctx.profiles.find, []

    def find_con_edicion_por_medio(user_ref):
        leido = find(user_ref)
        lecturas.append(leido)
        if len(lecturas) == 1:  # entre la lectura y la escritura de la baja, otra petición edita el perfil
            ctx.profiles.save(leido.with_personal(replace(DATOS, phone=None), ctx.clock.now(), None))
        return leido

    monkeypatch.setattr(ctx.profiles, "find", find_con_edicion_por_medio)
    ctx.service.deactivate(ANA, "ana")
    monkeypatch.undo()
    assert len(lecturas) == 2  # la primera escritura chocó y se repitió sobre lo nuevo
    final = ctx.profiles.find("ana")
    assert not final.active and final.personal.phone is None  # la edición tampoco se pierde


def test_repr_no_muestra_datos_personales(ctx):
    profile = ctx.service.update(ANA, "ana", DATOS)
    for texto in (repr(profile), repr(DATOS)):
        assert "Pérez" not in texto and "example.com" not in texto and "600" not in texto


def test_tildes_equivalentes_son_el_mismo_dato(ctx):
    ctx.service.update(ANA, "ana", PersonalData("José", "josé@example.com"))
    ctx.service.update(ANA, "ana", PersonalData("José", "JOSÉ@example.com"))
    assert len(ctx.bus.published) == 1


def test_un_admin_sobre_un_perfil_ajeno_deja_auditoria(ctx, caplog):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.get(ANA, "ana")  # el propio usuario no se audita
    ctx.service.get(ADMIN, "ana")
    with pytest.raises(ProfileNotFound):
        ctx.service.get(ADMIN, "nadie")  # el intento también cuenta
    ctx.service.deactivate(ADMIN, "ana")
    with pytest.raises(Forbidden):
        ctx.service.get(Actor("eva", "user", AHORA), "ana")  # sin permiso no hay auditoría, hay 403
    with pytest.raises(RecentLoginRequired):
        ctx.service.deactivate(replace(ADMIN, auth_time=AHORA - timedelta(hours=1)), "ana")
    auditoria = [r for r in caplog.records if getattr(r, "audit", False)]
    assert [(r.admin_ref, r.user_ref, r.action, r.result) for r in auditoria] == [
        ("jefa", "ana", "read", "ok"), ("jefa", "nadie", "read", "profile_not_found"),
        ("jefa", "ana", "deactivate", "ok"), ("jefa", "ana", "deactivate", "recent_login_required")]
    assert {r.name for r in auditoria} == {"services.profiles.audit"}
    linea = JsonFormatter().format(auditoria[0])
    assert '"admin_ref": "jefa"' in linea.replace('":"', '": "')
    for dato in (DATOS.full_name, DATOS.email, DATOS.phone):
        assert dato not in linea
