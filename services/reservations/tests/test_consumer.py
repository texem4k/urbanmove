import pytest

from services.reservations.consumer import handle, handler
from services.reservations.domain.errors import ConcurrentUpdate
from services.reservations.domain.model import ReservationStatus
from services.reservations.tests.conftest import BICI, PATIN, actor
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.consumer_loop import process_batch
from urbanmove_shared.envelope import EnvelopeError, new_event


def confirmada(ctx):
    reserva = ctx.service.create(actor(clock=ctx.clock), BICI)
    ctx.service.confirm(actor(), reserva.reservation_id)
    return reserva.reservation_id


def ride_started(source="rides", **datos):
    return new_event("RideStarted", source, {"ride_id": "11111111-1111-4111-8111-111111111111"} | datos)


def del_viaje(rid, vehicle_id=BICI, user_ref="ana"):
    return ride_started(reservation_id=rid, vehicle_id=vehicle_id, user_ref=user_ref)


def test_ride_started_completa_la_reserva_aunque_llegue_dos_veces(ctx):
    rid = confirmada(ctx)
    cola = InMemoryBus()  # aparte del bus de ctx, que también lleva los eventos de la tabla
    evento = del_viaje(rid)
    cola.publish("domain", evento)
    cola.publish("domain", evento)  # SQS puede entregar dos veces

    assert process_batch(cola, handler(ctx.service)) == 2  # las dos se confirman

    assert ctx.repo.get(rid).status == ReservationStatus.COMPLETED


def test_si_choca_con_otra_escritura_el_evento_no_se_confirma_y_se_reintenta(ctx, monkeypatch):
    rid = confirmada(ctx)
    cola = InMemoryBus()
    cola.publish("domain", del_viaje(rid))

    def choca(*_):
        raise ConcurrentUpdate("a la vez")

    monkeypatch.setattr(ctx.repo, "update", choca)
    assert process_batch(cola, handler(ctx.service)) == 0
    assert ctx.repo.get(rid).status == ReservationStatus.CONFIRMED


def test_con_otro_vehiculo_u_otro_usuario_se_confirma_sin_aplicarlo(ctx):
    rid = confirmada(ctx)
    handle(del_viaje(rid, vehicle_id=PATIN), ctx.service)
    handle(del_viaje(rid, user_ref="eve"), ctx.service)
    assert ctx.repo.get(rid).status == ReservationStatus.CONFIRMED


def test_de_otro_origen_o_sin_reserva_se_ignora(ctx):
    rid = confirmada(ctx)
    handle(ride_started("maintenance", reservation_id=rid), ctx.service)
    handle(ride_started(), ctx.service)  # viaje sin reserva previa
    handle(new_event("UserRegistered", "identity", {"user_ref": "ana"}), ctx.service)
    assert ctx.repo.get(rid).status == ReservationStatus.CONFIRMED


RID = "22222222-2222-4222-8222-222222222222"


@pytest.mark.parametrize("valor", ["no-es-uuid", 3, "", "11111111-1111-4111-8111-11111111111A"])
def test_un_reservation_id_mal_formado_va_a_la_dlq(ctx, valor):
    with pytest.raises(EnvelopeError):
        handle(del_viaje(valor), ctx.service)


@pytest.mark.parametrize("valor", ["no-es-uuid", 3, "", None, "11111111-1111-4111-8111-11111111111A"])
def test_un_vehicle_id_mal_formado_o_que_falta_va_a_la_dlq(ctx, valor):
    with pytest.raises(EnvelopeError):
        handle(del_viaje(RID, vehicle_id=valor), ctx.service)


@pytest.mark.parametrize("valor", [None, "", 3])
def test_sin_user_ref_va_a_la_dlq(ctx, valor):
    with pytest.raises(EnvelopeError):
        handle(del_viaje(RID, user_ref=valor), ctx.service)
