from datetime import timedelta

import pytest

from services.reservations.tests.conftest import BICI, PATIN, TTL, ZONA, actor
from services.reservations.domain.errors import (AvailabilityUnavailable, ConcurrentUpdate, Forbidden,
                                                 ReservationExpired, ReservationNotActive, ReservationNotFound,
                                                 VehicleNotAvailable, VehicleNotFound)
from services.reservations.domain.model import ReservationStatus
from services.reservations.domain.service import ReservationService


def reservar(ctx, vehicle_id=BICI, user_ref="ana"):
    return ctx.service.create(actor(user_ref, clock=ctx.clock), vehicle_id)


def test_crear_deja_la_reserva_pendiente_con_su_plazo_y_emite_vehicle_reserved(ctx):
    reserva = reservar(ctx)

    assert reserva.status == ReservationStatus.PENDING
    assert (reserva.vehicle_type, reserva.zone_id, reserva.user_ref) == ("bike", ZONA, "ana")
    assert reserva.expires_at == ctx.clock.now() + TTL
    assert ctx.repo.get(reserva.reservation_id) == reserva and reserva.version == 1
    [(topic, tipo, datos)] = ctx.eventos()
    assert (topic, tipo) == ("domain", "VehicleReserved")
    assert datos == {"reservation_id": reserva.reservation_id, "vehicle_id": BICI, "vehicle_type": "bike",
                     "zone_id": ZONA, "user_ref": "ana", "expires_at": "2026-01-01T00:01:00Z"}


@pytest.mark.parametrize("role", ["maintenance", "admin"])
def test_solo_los_usuarios_reservan(ctx, role):
    with pytest.raises(Forbidden):
        ctx.service.create(actor(role=role), BICI)
    assert ctx.catalog.llamadas == 0


@pytest.mark.parametrize("state, zona", [("RESERVED", ZONA), ("IN_USE", None), ("CHARGING", None),
                                         ("AVAILABLE", None)])
def test_un_vehiculo_no_disponible_se_rechaza_y_emite_reservation_rejected_sin_el_usuario(ctx, state, zona):
    ctx.catalog.poner(BICI, state=state, zone_id=zona)

    with pytest.raises(VehicleNotAvailable):
        reservar(ctx)

    [(topic, tipo, datos)] = ctx.eventos()
    assert (topic, tipo) == ("interactions", "ReservationRejected")
    assert datos == {"vehicle_id": BICI, "vehicle_type": "bike", "zone_id": zona, "vehicle_state": state,
                     "reason": "vehicle_not_available"}
    assert ctx.table.items == {}  # se publica directamente: no pasa por la tabla


def test_un_vehiculo_ya_reservado_se_rechaza_aunque_disponibilidad_aun_no_lo_sepa(ctx):
    reservar(ctx)  # el falso catálogo sigue diciendo AVAILABLE, como Disponibilidad unos instantes

    with pytest.raises(VehicleNotAvailable):
        reservar(ctx, user_ref="luis")

    assert ctx.eventos()[-1][1:] == ("ReservationRejected", {
        "vehicle_id": BICI, "vehicle_type": "bike", "zone_id": ZONA, "vehicle_state": "AVAILABLE",
        "reason": "already_reserved"})


def test_si_no_se_puede_publicar_el_rechazo_el_usuario_recibe_igualmente_su_respuesta(ctx, monkeypatch):
    ctx.catalog.poner(BICI, state="IN_USE", zone_id=None)

    def falla(*_):
        raise RuntimeError("SNS caído")

    monkeypatch.setattr(ctx.bus, "publish", falla)
    with pytest.raises(VehicleNotAvailable):
        reservar(ctx)


def test_una_vencida_que_l1_aun_no_marco_no_bloquea_el_vehiculo(ctx):
    vencida = reservar(ctx)
    ctx.clock.advance(TTL)

    nueva = reservar(ctx, user_ref="luis")

    assert nueva.status == ReservationStatus.PENDING
    assert ctx.repo.get(vencida.reservation_id).status == ReservationStatus.EXPIRED
    assert ctx.repo.get(vencida.reservation_id).ended_at == ctx.clock.now()
    tipos = [(topic, tipo) for topic, tipo, _ in ctx.eventos()]
    assert sorted(tipos[1:]) == [("domain", "ReservationExpired"), ("domain", "VehicleReserved")]
    assert ctx.service.expire_due() == 0  # ya no queda nada que caducar


def test_una_vigente_con_el_cerrojo_si_bloquea_el_vehiculo(ctx):
    vigente = reservar(ctx)
    ctx.clock.advance(TTL - timedelta(seconds=1))
    with pytest.raises(VehicleNotAvailable):
        reservar(ctx, user_ref="luis")
    assert ctx.repo.get(vigente.reservation_id).status == ReservationStatus.PENDING


def test_si_l1_caduca_la_anterior_a_la_vez_la_reserva_nueva_entra_igual(ctx, monkeypatch):
    vencida = reservar(ctx)
    ctx.clock.advance(TTL)
    create = ctx.repo.create

    def l1_gana(reservation, event, takeover=None):
        if takeover is not None:
            ctx.service.expire_due()  # L1 escribe justo antes: el takeover ya no encaja
        return create(reservation, event, takeover)

    monkeypatch.setattr(ctx.repo, "create", l1_gana)
    nueva = reservar(ctx, user_ref="luis")

    assert ctx.repo.get(nueva.reservation_id).status == ReservationStatus.PENDING
    assert ctx.repo.get(vencida.reservation_id).status == ReservationStatus.EXPIRED
    assert [tipo for _, tipo, _ in ctx.eventos()].count("ReservationExpired") == 1


@pytest.mark.parametrize("error", [VehicleNotFound("no"), AvailabilityUnavailable("caída")])
def test_los_errores_de_disponibilidad_no_reservan_nada(ctx, error):
    ctx.catalog.error = error
    with pytest.raises(type(error)):
        reservar(ctx)
    assert ctx.eventos() == []


def test_confirmar_renueva_el_plazo_y_emite_reservation_confirmed(ctx):
    reserva = reservar(ctx)
    ctx.clock.advance(timedelta(seconds=30))

    confirmada = ctx.service.confirm(actor(clock=ctx.clock), reserva.reservation_id)

    assert confirmada.status == ReservationStatus.CONFIRMED
    assert confirmada.confirmed_at == ctx.clock.now()
    assert confirmada.expires_at == ctx.clock.now() + TTL
    assert ctx.repo.get(reserva.reservation_id) == confirmada and confirmada.version == 2
    assert ctx.eventos()[-1] == ("domain", "ReservationConfirmed", {
        "reservation_id": reserva.reservation_id, "vehicle_id": BICI, "vehicle_type": "bike", "zone_id": ZONA,
        "user_ref": "ana", "expires_at": "2026-01-01T00:01:30Z"})  # el plazo nuevo


def test_no_se_confirma_dos_veces_ni_pasado_el_plazo(ctx):
    reserva = reservar(ctx)
    ctx.service.confirm(actor(), reserva.reservation_id)
    with pytest.raises(ReservationNotActive):
        ctx.service.confirm(actor(), reserva.reservation_id)

    otra = reservar(ctx, PATIN)
    ctx.clock.advance(TTL)
    with pytest.raises(ReservationExpired):
        ctx.service.confirm(actor(), otra.reservation_id)


def test_cancelar_libera_el_vehiculo_y_repetirla_no_emite_otro_evento(ctx):
    reserva = reservar(ctx)

    ctx.service.cancel(actor(), reserva.reservation_id)
    ctx.service.cancel(actor(), reserva.reservation_id)

    assert ctx.repo.get(reserva.reservation_id).status == ReservationStatus.CANCELLED
    assert [tipo for _, tipo, _ in ctx.eventos()] == ["VehicleReserved", "ReservationCancelled"]
    assert ctx.eventos()[-1] == ("domain", "ReservationCancelled", {  # cerrada: sin `expires_at`
        "reservation_id": reserva.reservation_id, "vehicle_id": BICI, "vehicle_type": "bike", "zone_id": ZONA,
        "user_ref": "ana"})
    assert reservar(ctx, user_ref="luis").status == ReservationStatus.PENDING  # el cerrojo se reutiliza


def test_dos_cancelaciones_a_la_vez_dan_las_dos_exito(ctx, monkeypatch):
    reserva = reservar(ctx)
    update = ctx.repo.update

    def la_otra_gana(before, after, event, ahora):
        update(before, after, event, ahora)  # la otra petición cancela primero...
        raise ConcurrentUpdate("a la vez")   # ...y esta choca con ella

    monkeypatch.setattr(ctx.repo, "update", la_otra_gana)
    ctx.service.cancel(actor(), reserva.reservation_id)
    assert ctx.repo.get(reserva.reservation_id).status == ReservationStatus.CANCELLED


def test_una_cancelacion_que_choca_con_otro_cambio_da_conflicto(ctx, monkeypatch):
    reserva = reservar(ctx)

    def choca(*_):
        raise ConcurrentUpdate("a la vez")

    monkeypatch.setattr(ctx.repo, "update", choca)
    with pytest.raises(ConcurrentUpdate):
        ctx.service.cancel(actor(), reserva.reservation_id)


def test_solo_la_persona_duena_ve_y_cambia_su_reserva(ctx):
    reserva = reservar(ctx)
    luis = actor("luis")
    for accion in (ctx.service.get, ctx.service.confirm, ctx.service.cancel):
        with pytest.raises(ReservationNotFound):
            accion(luis, reserva.reservation_id)
    assert ctx.repo.get(reserva.reservation_id).status == ReservationStatus.PENDING


def test_mis_reservas_las_mas_recientes_primero(ctx):
    primera = reservar(ctx)
    ctx.clock.advance(timedelta(seconds=1))
    segunda = reservar(ctx, PATIN)

    ids = [r.reservation_id for r in ctx.service.list_mine(actor(), 20)]

    assert ids == [segunda.reservation_id, primera.reservation_id]
    assert ctx.service.list_mine(actor("luis"), 20) == []
    assert len(ctx.service.list_mine(actor(), 1)) == 1


def test_expire_due_caduca_solo_las_vencidas_y_es_idempotente(ctx):
    pendiente = reservar(ctx)
    confirmada = reservar(ctx, PATIN)
    ctx.clock.advance(timedelta(seconds=30))
    ctx.service.confirm(actor(), confirmada.reservation_id)  # su plazo vuelve a empezar
    ctx.clock.advance(timedelta(seconds=30))

    assert ctx.service.expire_due() == 1
    assert ctx.service.expire_due() == 0

    caducada = ctx.repo.get(pendiente.reservation_id)
    assert (caducada.status, caducada.ended_at) == (ReservationStatus.EXPIRED, ctx.clock.now())
    assert ctx.repo.get(confirmada.reservation_id).status == ReservationStatus.CONFIRMED
    assert ctx.eventos()[-1] == ("domain", "ReservationExpired", {
        "reservation_id": pendiente.reservation_id, "vehicle_id": BICI, "vehicle_type": "bike", "zone_id": ZONA,
        "user_ref": "ana"})
    ctx.clock.advance(timedelta(seconds=30))
    assert ctx.service.expire_due() == 1
    assert reservar(ctx, user_ref="luis").status == ReservationStatus.PENDING  # el vehículo quedó libre


def test_expire_due_respeta_el_limite(ctx):
    reservar(ctx)
    reservar(ctx, PATIN)
    ctx.clock.advance(TTL)
    assert ctx.service.expire_due(limit=1) == 1
    assert ctx.service.expire_due(limit=1) == 1
    assert ctx.service.expire_due(limit=1) == 0


def test_expire_due_se_para_al_acabar_el_plazo_y_la_siguiente_llamada_sigue(ctx, monkeypatch):
    reservar(ctx)
    reservar(ctx, PATIN)
    ctx.clock.advance(TTL)
    leer = ctx.clock.now

    def lenta():  # cada reserva caducada "tarda" 6 s
        ahora = leer()
        ctx.clock.advance(timedelta(seconds=6))
        return ahora
    monkeypatch.setattr(ctx.clock, "now", lenta)

    assert ctx.service.expire_due(plazo=timedelta(seconds=10)) == 1  # la segunda ya no cabe
    assert ctx.service.expire_due(plazo=timedelta(seconds=10)) == 1
    assert ctx.service.expire_due(plazo=timedelta(seconds=10)) == 0


def test_expire_due_salta_lo_que_el_indice_aun_da_por_vencido_y_ya_no_lo_esta(ctx, monkeypatch):
    """El índice va por detrás: puede devolver una reserva ya cancelada. Se salta sin fallar."""
    cancelada = reservar(ctx)
    vencida = reservar(ctx, PATIN)
    ctx.service.cancel(actor(), cancelada.reservation_id)
    ctx.clock.advance(TTL)
    monkeypatch.setattr(ctx.repo, "due", lambda *_: [cancelada.reservation_id, vencida.reservation_id])

    assert ctx.service.expire_due() == 1
    assert ctx.repo.get(cancelada.reservation_id).status == ReservationStatus.CANCELLED
    assert ctx.repo.get(vencida.reservation_id).status == ReservationStatus.EXPIRED


def test_expire_due_salta_la_que_otra_peticion_cambia_a_la_vez(ctx, monkeypatch):
    reservar(ctx)
    ctx.clock.advance(TTL)

    def choca(*_):
        raise ConcurrentUpdate("a la vez")

    monkeypatch.setattr(ctx.repo, "update", choca)
    assert ctx.service.expire_due() == 0


def test_completar_desde_un_viaje_es_idempotente(ctx):
    reserva = reservar(ctx)
    ctx.service.confirm(actor(), reserva.reservation_id)
    ctx.clock.advance(TTL * 2)  # RideStarted puede llegar después del plazo

    ctx.service.complete(reserva.reservation_id, reserva.vehicle_id, reserva.user_ref)
    ctx.service.complete(reserva.reservation_id, reserva.vehicle_id, reserva.user_ref)

    guardada = ctx.repo.get(reserva.reservation_id)
    assert guardada.status == ReservationStatus.COMPLETED
    assert ctx.eventos()[-1][1] == "ReservationConfirmed"  # completar no emite evento: ya lo hace RideStarted
    assert reservar(ctx, user_ref="luis").status == ReservationStatus.PENDING


def test_completar_una_reserva_no_confirmada_o_que_no_existe_no_cambia_nada(ctx):
    reserva = reservar(ctx)
    ctx.service.complete(reserva.reservation_id, reserva.vehicle_id, reserva.user_ref)
    ctx.service.complete("no-existe", BICI, "ana")
    assert ctx.repo.get(reserva.reservation_id).status == ReservationStatus.PENDING


@pytest.mark.parametrize("vehiculo, usuario", [(PATIN, "ana"), (BICI, "eve")])
def test_un_viaje_con_otro_vehiculo_u_otro_usuario_no_completa_la_reserva(ctx, vehiculo, usuario):
    reserva = reservar(ctx)
    ctx.service.confirm(actor(), reserva.reservation_id)
    ctx.service.complete(reserva.reservation_id, vehiculo, usuario)
    assert ctx.repo.get(reserva.reservation_id).status == ReservationStatus.CONFIRMED


def test_el_plazo_debe_ser_positivo(ctx):
    with pytest.raises(ValueError):
        ReservationService(ctx.repo, ctx.catalog, ctx.bus, ctx.clock, timedelta(0))
