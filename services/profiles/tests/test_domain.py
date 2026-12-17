"""Tests de los casos de uso, sin HTTP."""
from dataclasses import replace

import pytest

from services.profiles.domain.errors import (ConcurrentUpdate, EmailUnavailable, Forbidden, IdentityUnavailable,
                                             InvalidProfile, ProfileDeactivated, ProfileNotFound)
from services.profiles.domain.model import Actor, PersonalData

ANA = Actor("ana", "user")
ADMIN = Actor("jefa", "admin")
DATOS = PersonalData("Ana Pérez", "ana@example.com", "+34600111222")


def test_actualizar_emite_los_campos_pero_no_los_valores(ctx):
    ctx.service.create_empty("ana")
    ctx.service.update(ANA, "ana", DATOS)
    [(topic, evento)] = ctx.bus.published
    assert (topic, evento.event_type, evento.source) == ("domain", "UserProfileUpdated", "profiles")
    assert evento.data == {"user_ref": "ana", "updated_fields": ["full_name", "email", "phone"]}

    ctx.service.update(ANA, "ana", replace(DATOS, phone=None))
    assert ctx.bus.published[-1][1].data["updated_fields"] == ["phone"]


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
])
def test_datos_invalidos(ctx, cambio):
    with pytest.raises(InvalidProfile):
        ctx.service.update(ANA, "ana", replace(DATOS, **cambio))


def test_baja_anonimiza_y_es_definitiva(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.deactivate(ANA, "ana")
    ctx.service.deactivate(ANA, "ana")
    assert [e.event_type for _, e in ctx.bus.published] == ["UserProfileUpdated", "UserDeactivated"]
    assert ctx.bus.published[-1][1].data == {"user_ref": "ana"}

    # Ni un token aún vigente ni un UserRegistered repetido la deshacen.
    with pytest.raises(ProfileDeactivated):
        ctx.service.update(ANA, "ana", DATOS)
    ctx.service.create_empty("ana")
    guardado = ctx.profiles.find("ana")
    assert not guardado.active and guardado.personal is None


def test_una_edicion_simultanea_no_deshace_la_baja(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    leido = ctx.profiles.find("ana")
    ctx.service.deactivate(ANA, "ana")
    with pytest.raises(ConcurrentUpdate):
        ctx.profiles.save(leido.with_personal(DATOS, ctx.clock.now()))
    assert not ctx.profiles.find("ana").active


def test_cambiar_el_correo_cambia_antes_el_del_login(ctx):
    ctx.service.update(ANA, "ana", DATOS)
    ctx.service.update(ANA, "ana", replace(DATOS, email="nuevo@example.com"), "mi-clave")
    assert ctx.login_email.calls == [("ana", "ana@example.com", None), ("ana", "nuevo@example.com", "mi-clave")]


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
    for intruso in (Actor("eva", "user"), Actor("leo", "maintenance")):
        with pytest.raises(Forbidden):
            ctx.service.get(intruso, "ana")
        with pytest.raises(Forbidden):
            ctx.service.deactivate(intruso, "ana")
    with pytest.raises(Forbidden):
        ctx.service.update(ADMIN, "ana", DATOS)  # ni siquiera admin edita datos ajenos
    assert ctx.service.get(ADMIN, "ana").personal == DATOS
    ctx.service.deactivate(ADMIN, "ana")


def test_perfil_inexistente(ctx):
    with pytest.raises(ProfileNotFound):
        ctx.service.get(ANA, "ana")
    with pytest.raises(ProfileNotFound):
        ctx.service.deactivate(ANA, "ana")


def test_repr_no_muestra_datos_personales(ctx):
    profile = ctx.service.update(ANA, "ana", DATOS)
    for texto in (repr(profile), repr(DATOS)):
        assert "Pérez" not in texto and "example.com" not in texto and "600" not in texto
