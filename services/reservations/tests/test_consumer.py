import pytest

from services.reservations.consumer import handle, handler
from services.reservations.domain.model import ReservationStatus
from services.reservations.tests.conftest import BICI, actor
from urbanmove_shared.consumer_loop import process_batch
from urbanmove_shared.envelope import EnvelopeError, new_event


def confirmada(ctx):
    reserva = ctx.service.create(actor(clock=ctx.clock), BICI)
    ctx.service.confirm(actor(), reserva.reservation_id)
    return reserva.reservation_id


def ride_started(source="rides", **datos):
    return new_event("RideStarted", source, {"ride_id": "11111111-1111-4111-8111-111111111111"} | datos)


def test_ride_started_completa_la_reserva_aunque_llegue_dos_veces(ctx):
    rid = confirmada(ctx)
    evento = ride_started(reservation_id=rid)
    ctx.bus.publish("domain", evento)
    ctx.bus.publish("domain", evento)  # SQS puede entregar dos veces

    process_batch(ctx.bus, handler(ctx.service))

    assert ctx.repo.get(rid).status == ReservationStatus.COMPLETED


def test_de_otro_origen_o_sin_reserva_se_ignora(ctx):
    rid = confirmada(ctx)
    handle(ride_started("maintenance", reservation_id=rid), ctx.service)
    handle(ride_started(), ctx.service)  # viaje sin reserva previa
    handle(new_event("UserRegistered", "identity", {"user_ref": "ana"}), ctx.service)
    assert ctx.repo.get(rid).status == ReservationStatus.CONFIRMED


@pytest.mark.parametrize("valor", ["no-es-uuid", 3, "", "11111111-1111-4111-8111-11111111111A"])
def test_reservation_id_mal_formado_va_a_la_dlq(ctx, valor):
    with pytest.raises(EnvelopeError):
        handle(ride_started(reservation_id=valor), ctx.service)
