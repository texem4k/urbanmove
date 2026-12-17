"""Tests de los casos de uso, sin HTTP."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import jwt
import pytest

from services.identity.domain.errors import (AccountNotFound, ConcurrentUpdate, EmailAlreadyRegistered,
                                             InvalidCredentials, InvalidRegistration, InvalidToken,
                                             WrongPassword)
from services.identity.domain.model import Role
from services.identity.domain.passwords import hash_password, verify_password

EMAIL, PASSWORD = "ana@example.com", "una-clave-larga"


def test_password_con_sal_y_verificable():
    uno, otro = hash_password(PASSWORD), hash_password(PASSWORD)
    assert uno != otro and PASSWORD not in uno
    assert verify_password(PASSWORD, uno) and not verify_password("otra", uno)


def test_registro_emite_evento_sin_datos_personales(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    [(topic, evento)] = ctx.bus.published
    assert (topic, evento.event_type, evento.source) == ("domain", "UserRegistered", "identity")
    assert evento.data == {"user_ref": account.user_ref, "role": "user"}
    assert account.user_id not in evento.to_json()


def test_la_cuenta_no_guarda_ni_muestra_el_correo(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    assert EMAIL not in account.email_hash
    for secreto in (account.user_id, account.email_hash, account.password_hash):
        assert secreto not in repr(account)


def test_correo_duplicado_aunque_cambien_mayusculas(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    with pytest.raises(EmailAlreadyRegistered):
        ctx.service.register("  ANA@Example.com ", PASSWORD)
    assert len(ctx.bus.published) == 1


def test_altas_simultaneas_solo_una_gana(ctx):
    def alta(_):
        try:
            return ctx.service.register(EMAIL, PASSWORD)
        except EmailAlreadyRegistered:
            return None

    with ThreadPoolExecutor(8) as hilos:
        creadas = [cuenta for cuenta in hilos.map(alta, range(8)) if cuenta]
    assert len(creadas) == len(ctx.bus.published) == 1


@pytest.mark.parametrize("email, password", [
    ("sin-arroba", PASSWORD), ("a@b", PASSWORD), ("a b@example.com", PASSWORD), ("a@example..com", PASSWORD),
    (EMAIL, "corta"), (EMAIL, "x" * 129),
])
def test_registro_invalido(ctx, email, password):
    with pytest.raises(InvalidRegistration):
        ctx.service.register(email, password)


def test_login_no_distingue_el_motivo_del_fallo(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    with pytest.raises(InvalidCredentials) as mala:
        ctx.service.login(EMAIL, "incorrecta")
    with pytest.raises(InvalidCredentials) as desconocido:
        ctx.service.login("nadie@example.com", PASSWORD)
    assert str(mala.value) == str(desconocido.value)


def test_access_token_lleva_seudonimo_y_rol(ctx):
    account = ctx.service.register(EMAIL, PASSWORD, Role.MAINTENANCE)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    claims = jwt.decode(token, ctx.jwt_key, algorithms=["HS256"], options={"verify_signature": True,
                        "verify_exp": False, "verify_iat": False}, issuer="urbanmove-identity")
    assert (claims["sub"], claims["role"], claims["type"]) == (account.user_ref, "maintenance", "access")
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert account.user_id not in str(claims)


def test_refresh_hasta_que_caduca(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    ctx.clock.advance(timedelta(days=6))
    assert ctx.service.refresh(tokens.refresh_token)[1] == 15 * 60
    ctx.clock.advance(timedelta(days=1))
    with pytest.raises(InvalidToken):
        ctx.service.refresh(tokens.refresh_token)


def test_refresh_rechaza_tokens_ajenos(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    access = ctx.service.login(EMAIL, PASSWORD).access_token
    claims = {"sub": account.user_ref, "type": "refresh", "iss": "urbanmove-identity", "exp": 9999999999}
    falsificado = jwt.encode(claims, "x" * 32, algorithm="HS256")
    sin_firma = jwt.encode(claims, None, algorithm="none")
    for token in (access, falsificado, sin_firma, "basura"):
        with pytest.raises(InvalidToken):
            ctx.service.refresh(token)


def test_cambiar_el_correo_cambia_el_login_y_libera_el_anterior(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    ctx.service.change_email(tokens.access_token, " Nuevo@Example.com ", PASSWORD)
    ctx.service.change_email(tokens.access_token, "nuevo@example.com", None)  # repetir no pide contraseña

    ctx.service.login("nuevo@example.com", PASSWORD)
    with pytest.raises(InvalidCredentials):
        ctx.service.login(EMAIL, PASSWORD)
    assert ctx.service.register(EMAIL, PASSWORD).user_ref != account.user_ref


def test_cambio_de_correo_rechazado(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    ctx.service.register("eva@example.com", PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    for token, email, password, error in [
        (tokens.access_token, "nuevo@example.com", None, WrongPassword),
        (tokens.access_token, "nuevo@example.com", "incorrecta", WrongPassword),
        (tokens.access_token, "eva@example.com", PASSWORD, EmailAlreadyRegistered),
        (tokens.access_token, "mal", PASSWORD, InvalidRegistration),
        (tokens.refresh_token, "nuevo@example.com", PASSWORD, InvalidToken),
    ]:
        with pytest.raises(error):
            ctx.service.change_email(token, email, password)
    ctx.service.login(EMAIL, PASSWORD)


def test_cambio_de_correo_simultaneo_con_la_baja(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    ctx.service.deactivate(account.user_ref)
    with pytest.raises(ConcurrentUpdate):
        ctx.accounts.change_email(account, "otro-hash")
    with pytest.raises(InvalidToken):
        ctx.service.change_email(token, "nuevo@example.com", PASSWORD)


def test_baja_borra_la_correspondencia_y_corta_el_acceso(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    ctx.service.deactivate(account.user_ref)
    ctx.service.deactivate(account.user_ref)  # repetir no falla

    guardada = ctx.accounts.find_by_user_ref(account.user_ref)
    assert not guardada.active
    assert (guardada.user_id, guardada.email_hash, guardada.password_hash) == (None, None, None)
    with pytest.raises(InvalidCredentials):
        ctx.service.login(EMAIL, PASSWORD)
    with pytest.raises(InvalidToken):
        ctx.service.refresh(tokens.refresh_token)
    # Si vuelve, es otra persona a efectos de analítica.
    assert ctx.service.register(EMAIL, PASSWORD).user_ref != account.user_ref


def test_baja_de_cuenta_desconocida(ctx):
    with pytest.raises(AccountNotFound):
        ctx.service.deactivate("no-existe")
