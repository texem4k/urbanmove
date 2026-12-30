"""Tests de los casos de uso, sin HTTP."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier

import jwt
import pytest

from services.identity.adapters.jwt_tokens import JwtTokenService
from services.identity.domain import service
from services.identity.domain.errors import (AccountNotFound, ConcurrentUpdate, EmailAlreadyRegistered,
                                             InvalidCredentials, InvalidEmail, InvalidPassword, InvalidToken,
                                             TooManyAttempts, TooManyEmailChanges, WrongPassword)
from services.identity.domain.model import Role
from services.identity.domain.passwords import hash_password, verify_password
from urbanmove_shared.pseudonym import pseudonymize, user_ref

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


def test_altas_simultaneas_solo_una_gana(ctx, monkeypatch):
    # Los dos hilos llegan a guardar a la vez, cuando ya han hecho todas sus comprobaciones.
    a_la_vez, original = Barrier(2, timeout=5), ctx.accounts.create
    monkeypatch.setattr(ctx.accounts, "create", lambda *args: (a_la_vez.wait(), original(*args)))

    def alta(_):
        try:
            return ctx.service.register(EMAIL, PASSWORD)
        except EmailAlreadyRegistered:
            return None

    with ThreadPoolExecutor(2) as hilos:
        creadas = [cuenta for cuenta in hilos.map(alta, range(2)) if cuenta]
    assert len(creadas) == len(ctx.bus.published) == 1


@pytest.mark.parametrize("email, password, error", [
    ("sin-arroba", PASSWORD, InvalidEmail), ("a@b", PASSWORD, InvalidEmail), ("", PASSWORD, InvalidEmail),
    ("a b@example.com", PASSWORD, InvalidEmail), ("a\x00@example.com", PASSWORD, InvalidEmail),
    ("a\u200b@example.com", PASSWORD, InvalidEmail), ("a@example..com", PASSWORD, InvalidEmail),
    (EMAIL, "corta", InvalidPassword), (EMAIL, "x" * 129, InvalidPassword),
])
def test_registro_invalido(ctx, email, password, error):
    with pytest.raises(error):
        ctx.service.register(email, password)


def test_login_no_distingue_el_motivo_del_fallo(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    with pytest.raises(InvalidCredentials) as mala:
        ctx.service.login(EMAIL, "incorrecta")
    with pytest.raises(InvalidCredentials) as desconocido:
        ctx.service.login("nadie@example.com", PASSWORD)
    with pytest.raises(InvalidCredentials) as vacio:
        ctx.service.login(" ", PASSWORD)
    assert str(mala.value) == str(desconocido.value) == str(vacio.value)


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
    otro_emisor = jwt.encode(claims | {"iss": "otro"}, ctx.jwt_key, algorithm="HS256")
    sin_firma = jwt.encode(claims, None, algorithm="none")
    for token in (access, falsificado, otro_emisor, sin_firma, "basura"):
        with pytest.raises(InvalidToken):
            ctx.service.refresh(token)


def _cambio(ctx, token, email, password=PASSWORD, version=1):
    return ctx.service.reserve_email(token, email, password, version)


def _guardado(ctx, account, version, change_id=None):
    """Lo que hace el evento `UserProfileUpdated` de Perfiles."""
    ctx.service.apply_profile_saved(account.user_ref, version, change_id)


def _puede_entrar(ctx, email):
    try:
        return bool(ctx.service.login(email, PASSWORD))
    except InvalidCredentials:
        return False


def test_el_correo_reservado_no_cambia_el_login_hasta_activarse(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    change_id = _cambio(ctx, token, " Nuevo@Example.com ")
    assert _puede_entrar(ctx, EMAIL) and not _puede_entrar(ctx, "nuevo@example.com")
    with pytest.raises(EmailAlreadyRegistered):
        ctx.service.register("nuevo@example.com", PASSWORD)

    _guardado(ctx, account, 1, change_id)
    _guardado(ctx, account, 1, change_id)  # el evento puede repetirse
    assert _puede_entrar(ctx, "nuevo@example.com") and not _puede_entrar(ctx, EMAIL)
    assert ctx.service.register(EMAIL, PASSWORD).user_ref != account.user_ref  # el anterior queda libre


@pytest.mark.parametrize("orden", [(0, 1), (1, 0)])
def test_gana_el_ultimo_cambio_aunque_los_eventos_lleguen_desordenados(ctx, orden):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    # Cambia de correo y vuelve al original antes de que se procese el primer evento.
    cambios = [(1, _cambio(ctx, token, "nuevo@example.com", version=1)), (2, _cambio(ctx, token, EMAIL, None, 2))]
    for i in orden:
        _guardado(ctx, account, *cambios[i])
    assert _puede_entrar(ctx, EMAIL) and not _puede_entrar(ctx, "nuevo@example.com")
    ctx.service.register("nuevo@example.com", PASSWORD)


def test_un_evento_sin_cambio_de_correo_que_se_adelanta_no_pierde_el_correo(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    change_id = _cambio(ctx, token, "nuevo@example.com", version=1)
    # Versión 2: solo cambia el nombre, pero su evento dice qué correo está vigente. Llega antes que el de la 1.
    _guardado(ctx, account, 2, change_id)
    _guardado(ctx, account, 1, change_id)
    assert _puede_entrar(ctx, "nuevo@example.com") and not _puede_entrar(ctx, EMAIL)


def test_una_reserva_repetida_con_retraso_no_revierte_el_login(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    primero = _cambio(ctx, token, "segundo@example.com", version=1)
    _guardado(ctx, account, 1, primero)
    _guardado(ctx, account, 2, _cambio(ctx, token, "tercero@example.com", version=2))

    with pytest.raises(ConcurrentUpdate):
        _cambio(ctx, token, "segundo@example.com", version=1)
    _guardado(ctx, account, 1, primero)
    assert _puede_entrar(ctx, "tercero@example.com") and not _puede_entrar(ctx, "segundo@example.com")


def test_repetir_la_reserva_devuelve_el_mismo_id(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    primero = _cambio(ctx, token, "nuevo@example.com")
    assert _cambio(ctx, token, " NUEVO@example.com") == primero
    assert _cambio(ctx, token, "nuevo@example.com", version=2) != primero  # otra versión, otro cambio
    assert len(ctx.accounts.find_by_user_ref(account.user_ref).email_changes) == 2


def test_maximo_de_reservas_sin_confirmar(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    for i in range(service.EMAIL_CHANGES_MAX):
        _cambio(ctx, token, f"nuevo{i}@example.com")
    with pytest.raises(TooManyEmailChanges):
        _cambio(ctx, token, "otro@example.com")
    _guardado(ctx, account, 1)  # se guarda otro campo: ninguna de las reservas puede confirmarse ya
    assert ctx.accounts.find_by_user_ref(account.user_ref).email_changes == ()
    ctx.service.register("nuevo0@example.com", PASSWORD)
    _cambio(ctx, token, "otro@example.com", version=2)


def test_una_reserva_que_no_se_guarda_se_libera_con_el_siguiente_guardado(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    _cambio(ctx, token, "abandonado@example.com", version=1)  # Perfiles no llega a guardarla
    _guardado(ctx, account, 1)  # otra edición, que solo cambia el nombre, ganó esa versión
    assert _puede_entrar(ctx, EMAIL)
    ctx.service.register("abandonado@example.com", PASSWORD)


def test_las_reservas_posteriores_al_guardado_siguen_vivas(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    pendiente = _cambio(ctx, token, "nuevo@example.com", version=3)
    _guardado(ctx, account, 2)  # un guardado anterior, que llega tarde
    _guardado(ctx, account, 3, pendiente)
    assert _puede_entrar(ctx, "nuevo@example.com")


def test_reserva_rechazada(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    ctx.service.register("eva@example.com", PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    for token, email, password, error in [
        (tokens.access_token, "nuevo@example.com", None, WrongPassword),
        (tokens.access_token, "nuevo@example.com", "incorrecta", WrongPassword),
        (tokens.access_token, "eva@example.com", PASSWORD, EmailAlreadyRegistered),
        (tokens.access_token, "mal", PASSWORD, InvalidEmail),
        (tokens.refresh_token, "nuevo@example.com", PASSWORD, InvalidToken),
    ]:
        with pytest.raises(error):
            _cambio(ctx, token, email, password)
    ctx.service.register("nuevo@example.com", PASSWORD)


def test_una_escritura_sobre_datos_viejos_no_cambia_nada(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    leida = ctx.accounts.find_by_user_ref(ctx.bus.published[0][1].data["user_ref"])
    _cambio(ctx, token, "nuevo@example.com")
    with pytest.raises(ConcurrentUpdate):
        ctx.accounts.replace(leida, leida.deactivated(ctx.clock.now()))
    assert _puede_entrar(ctx, EMAIL)


def test_la_baja_libera_tambien_el_correo_reservado(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    change_id = _cambio(ctx, token, "nuevo@example.com")
    ctx.service.deactivate(account.user_ref)
    ctx.service.register("nuevo@example.com", "la-clave-de-otro")

    _guardado(ctx, account, 1, change_id)  # llega tarde
    assert not _puede_entrar(ctx, "nuevo@example.com")
    ctx.service.login("nuevo@example.com", "la-clave-de-otro")
    with pytest.raises(InvalidToken):
        _cambio(ctx, token, "otro@example.com")


def test_parametros_reales_de_argon2(monkeypatch):
    monkeypatch.undo()  # sin los parámetros baratos de conftest
    assert hash_password(PASSWORD).startswith("$argon2id$v=19$m=7168,t=5,p=1$")


def test_mayusculas_y_tildes_equivalentes(ctx):
    nfc, nfd = "jos\u00e9@example.com", "jose\u0301@example.com"
    ctx.service.register(nfc, "contrase\u00f1a-larga")
    ctx.service.login(nfd.upper(), "contrasen\u0303a-larga")
    with pytest.raises(EmailAlreadyRegistered):
        ctx.service.register(nfd, PASSWORD)


def test_los_seudonimos_dependen_de_la_clave(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    assert account.user_ref == user_ref(account.user_id, "p" * 32)
    assert account.email_hash == pseudonymize(EMAIL, "p" * 32, "email")


def test_login_calcula_la_contrasena_aunque_el_correo_no_exista(ctx, monkeypatch):
    calculos = []
    monkeypatch.setattr(service, "verify_password", lambda *args: calculos.append(args) or False)
    with pytest.raises(InvalidCredentials):
        ctx.service.login("nadie@example.com", PASSWORD)
    assert len(calculos) == 1


def test_la_baja_marca_la_cuenta_y_solo_vacia_la_contrasena(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    antes = ctx.accounts.find_by_user_ref(account.user_ref)
    momento = ctx.clock.now()
    ctx.service.deactivate(account.user_ref)
    ctx.clock.advance(timedelta(hours=1))
    ctx.service.deactivate(account.user_ref)  # repetir no falla ni cambia la fecha

    despues = ctx.accounts.find_by_user_ref(account.user_ref)
    assert despues == replace(antes, active=False, deactivated_at=momento, password_hash="",
                              version=antes.version + 1)
    with pytest.raises(InvalidCredentials):
        ctx.service.login(EMAIL, PASSWORD)
    with pytest.raises(InvalidToken):
        ctx.service.refresh(tokens.refresh_token)
    # Puede volver a registrarse con el mismo correo, y es una cuenta nueva.
    assert ctx.service.register(EMAIL, PASSWORD).user_ref != account.user_ref
    assert ctx.accounts.find_by_user_ref(account.user_ref) == despues


def test_renovar_el_token_no_cuenta_como_volver_a_entrar(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    entrada = ctx.clock.now()
    tokens = ctx.service.login(EMAIL, PASSWORD)
    ctx.clock.advance(timedelta(hours=1))
    for token in (tokens.access_token, ctx.service.refresh(tokens.refresh_token)[0]):
        claims = jwt.decode(token, options={"verify_signature": False})
        assert claims["auth_time"] == entrada.timestamp()


@pytest.mark.parametrize("email", ["J\u030cose@x.es", "\u0130a@x.es", "JOSE\u0301@X.ES", "\u03a3\u03a3@x.gr"])
def test_normalizar_dos_veces_da_lo_mismo(email):
    una = service._correo_valido(email)
    assert service._correo_valido(una) == una


@pytest.mark.parametrize("clave, servicio, access, refresh", [
    ("corta", "s" * 32, timedelta(minutes=1), timedelta(days=1)),
    ("j" * 32, "corta", timedelta(minutes=1), timedelta(days=1)),
    ("j" * 32, "j" * 32, timedelta(minutes=1), timedelta(days=1)),  # la de servicio debe ser otra
    ("j" * 32, "s" * 32, timedelta(0), timedelta(days=1)),
    ("j" * 32, "s" * 32, timedelta(minutes=-1), timedelta(days=1)),
    ("j" * 32, "s" * 32, timedelta(days=2), timedelta(days=1)),
])
def test_configuracion_de_tokens_invalida(ctx, clave, servicio, access, refresh):
    with pytest.raises(ValueError):
        JwtTokenService(clave, ctx.clock, access, refresh, servicio)


@pytest.mark.parametrize("quitar, poner", [
    ("sub", {}), ("auth_time", {}), (None, {"sub": ""}), (None, {"sub": 7}), (None, {"auth_time": "ayer"}),
    (None, {"auth_time": True}), (None, {"exp": "mañana"}),
])
def test_un_token_bien_firmado_pero_incompleto_se_rechaza(ctx, quitar, poner):
    ctx.service.register(EMAIL, PASSWORD)
    tokens = ctx.service.login(EMAIL, PASSWORD)
    for token in (tokens.access_token, tokens.refresh_token):
        claims = jwt.decode(token, ctx.jwt_key, algorithms=["HS256"], options={"verify_signature": False})
        claims.pop(quitar, None)
        roto = jwt.encode(claims | poner, ctx.jwt_key, algorithm="HS256")
        with pytest.raises(InvalidToken):
            ctx.tokens.verify_access(roto)
        with pytest.raises(InvalidToken):
            ctx.tokens.verify_refresh(roto)


def test_baja_de_cuenta_desconocida(ctx):
    with pytest.raises(AccountNotFound):
        ctx.service.deactivate("no-existe")


def test_una_cuenta_de_baja_no_entra_aunque_el_repositorio_la_devuelva(ctx, monkeypatch):
    account = ctx.service.register(EMAIL, PASSWORD)
    ctx.service.deactivate(account.user_ref)
    de_baja = ctx.accounts.find_by_user_ref(account.user_ref)
    monkeypatch.setattr(ctx.accounts, "find_by_email_hash", lambda _: de_baja)
    with pytest.raises(InvalidCredentials):
        ctx.service.login(EMAIL, PASSWORD)


def test_el_sexto_intento_fallido_bloquea_sin_calcular_el_hash(ctx, monkeypatch):
    ctx.service.register(EMAIL, PASSWORD)
    for _ in range(service.MAX_INTENTOS):
        with pytest.raises(InvalidCredentials):
            ctx.service.login(EMAIL, "otra-clave-mala")
    calculos = []
    original = service.verify_password
    monkeypatch.setattr(service, "verify_password", lambda *a: calculos.append(1) or original(*a))
    with pytest.raises(TooManyAttempts) as bloqueo:
        ctx.service.login(EMAIL, PASSWORD)  # ni con la buena
    assert bloqueo.value.retry_after == 15 * 60 and calculos == []
    ctx.clock.advance(timedelta(minutes=14))
    with pytest.raises(TooManyAttempts) as bloqueo:
        ctx.service.login(EMAIL, PASSWORD)
    assert bloqueo.value.retry_after == 60
    ctx.clock.advance(timedelta(minutes=1))
    ctx.service.login(EMAIL, PASSWORD)


def test_un_login_correcto_pone_a_cero_los_intentos(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    for _ in range(service.MAX_INTENTOS - 1):
        with pytest.raises(InvalidCredentials):
            ctx.service.login(EMAIL, "otra-clave-mala")
    ctx.service.login(EMAIL, PASSWORD)
    assert ctx.accounts.find_login_attempts(account.user_ref).failures == 0  # a cero, no borrado
    for _ in range(service.MAX_INTENTOS):
        with pytest.raises(InvalidCredentials):
            ctx.service.login(EMAIL, "otra-clave-mala")


def test_los_fallos_viejos_no_cuentan(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    for _ in range(service.MAX_INTENTOS):
        with pytest.raises(InvalidCredentials):
            ctx.service.login(EMAIL, "otra-clave-mala")
    ctx.clock.advance(service.VENTANA_INTENTOS)
    ctx.service.login(EMAIL, PASSWORD)


def test_muchos_intentos_a_la_vez_no_saltan_el_limite(ctx, monkeypatch):
    ctx.service.register(EMAIL, PASSWORD)
    calculos, original = [], service.verify_password
    monkeypatch.setattr(service, "verify_password", lambda *a: calculos.append(1) or original(*a))

    def intento(_):
        try:
            ctx.service.login(EMAIL, "otra-clave-mala")
        except (InvalidCredentials, TooManyAttempts) as error:
            return type(error)

    with ThreadPoolExecutor(20) as hilos:
        resultados = list(hilos.map(intento, range(40)))
    # Exactamente el límite: ni se pasa, ni se pierde ningún intento permitido.
    assert len(calculos) == service.MAX_INTENTOS
    assert resultados.count(InvalidCredentials) == service.MAX_INTENTOS
    assert resultados.count(TooManyAttempts) == 40 - service.MAX_INTENTOS


def test_el_cambio_de_correo_no_sirve_para_probar_contrasenas(ctx, monkeypatch):
    ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    for _ in range(service.MAX_INTENTOS):
        with pytest.raises(WrongPassword):
            _cambio(ctx, token, "nuevo@example.com", "otra-clave-mala")
    calculos, original = [], service.verify_password
    monkeypatch.setattr(service, "verify_password", lambda *a: calculos.append(1) or original(*a))
    with pytest.raises(TooManyAttempts):
        _cambio(ctx, token, "nuevo@example.com")  # ni con la buena
    with pytest.raises(TooManyAttempts):
        ctx.service.login(EMAIL, PASSWORD)  # el contador es el mismo que el del login
    assert calculos == []


def test_login_y_cambio_de_correo_comparten_el_contador(ctx):
    account = ctx.service.register(EMAIL, PASSWORD)
    token = ctx.service.login(EMAIL, PASSWORD).access_token
    for _ in range(service.MAX_INTENTOS - 1):
        with pytest.raises(InvalidCredentials):
            ctx.service.login(EMAIL, "otra-clave-mala")
    _cambio(ctx, token, "nuevo@example.com")  # la contraseña correcta pone el contador a cero
    assert ctx.accounts.find_login_attempts(account.user_ref).failures == 0
    for _ in range(service.MAX_INTENTOS):
        with pytest.raises(WrongPassword):
            _cambio(ctx, token, "otro@example.com", "otra-clave-mala", version=2)
    with pytest.raises(TooManyAttempts):
        ctx.service.login(EMAIL, PASSWORD)


def test_un_correo_que_no_existe_no_deja_rastro(ctx):
    for _ in range(service.MAX_INTENTOS + 2):
        with pytest.raises(InvalidCredentials):
            ctx.service.login("nadie@example.com", PASSWORD)
    assert not [k for k in ctx.table.items if k[0].startswith("ATTEMPTS#")]


def test_cerrar_las_sesiones_invalida_los_refresh_tokens(ctx):
    ctx.service.register(EMAIL, PASSWORD)
    vieja, otra = ctx.service.login(EMAIL, PASSWORD), ctx.service.login(EMAIL, PASSWORD)
    ctx.service.revoke_sessions(vieja.access_token)
    for tokens in (vieja, otra):
        with pytest.raises(InvalidToken):
            ctx.service.refresh(tokens.refresh_token)
    nueva = ctx.service.login(EMAIL, PASSWORD)
    ctx.service.refresh(nueva.refresh_token)
    with pytest.raises(InvalidToken):
        ctx.service.revoke_sessions(nueva.refresh_token)  # hace falta un access token
