"""Reglas de negocio y repositorios: cada test se ejecuta en memoria y contra DynamoDB (moto)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from services.maintenance.adapters.aws import dynamodb_repository
from services.maintenance.domain.errors import (ConcurrentUpdate, Forbidden, InvalidTransition, OrderAlreadyOpen,
                                                OrderNotFound)
from services.maintenance.domain.model import OrderReason, OrderStatus, TaskKind, TaskStatus, VehicleType
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Actor

AHORA = datetime(2026, 1, 1, tzinfo=timezone.utc)
LEO = Actor("leo", "maintenance", AHORA)


def abrir(ctx, vehicle_id="v1", **cambios):
    datos = {"vehicle_type": VehicleType.SCOOTER, "zone_id": "triana", "reason": OrderReason.LOW_BATTERY} | cambios
    ctx.clock.advance(timedelta(seconds=1))
    return ctx.service.create_order(LEO, vehicle_id, **datos)


def avanzar(ctx, order, hasta, kind=TaskKind.RECHARGE):
    """Lleva la orden por el ciclo, desde su estado actual hasta `hasta`."""
    order = ctx.service.get_order(LEO, order.order_id)
    pasos = {OrderStatus.WITHDRAWN: lambda: ctx.service.withdraw(LEO, order.order_id),
             OrderStatus.IN_PROGRESS: lambda: ctx.service.start_task(LEO, order.order_id, kind, "rueda pinchada"),
             OrderStatus.COMPLETED: lambda: ctx.service.complete(LEO, order.order_id),
             OrderStatus.RETURNED: lambda: ctx.service.return_to_service(LEO, order.order_id)}
    for estado, paso in list(pasos.items())[list(OrderStatus).index(order.status):]:
        ctx.clock.advance(timedelta(seconds=1))
        order = paso()
        if estado is hasta:
            return order
    raise AssertionError(hasta)


def test_crear_orden_la_guarda_y_emite_el_evento(ctx):
    order = abrir(ctx, description="pantalla rota")
    assert order.status is OrderStatus.CREATED and order.created_by == "leo"
    assert ctx.service.get_order(LEO, order.order_id) == order
    [evento] = ctx.events()
    assert (evento.event_type, evento.source) == ("MaintenanceOrderCreated", "maintenance")
    # Sin la descripción, que es texto libre.
    assert evento.data == {"order_id": order.order_id, "vehicle_id": "v1", "vehicle_type": "scooter",
                           "zone_id": "triana", "reason": "LOW_BATTERY"}


def test_una_sola_orden_abierta_por_vehiculo(ctx):
    primera = abrir(ctx, "v1")
    with pytest.raises(OrderAlreadyOpen) as error:
        abrir(ctx, "v1", reason=OrderReason.BREAKDOWN)
    assert error.value.order_id == primera.order_id
    assert len(ctx.events()) == 1
    assert ctx.service.list_orders(LEO).orders == [primera]
    abrir(ctx, "v2")


def test_dos_altas_simultaneas_solo_gana_una(ctx):
    def intentar(_):
        try:
            return ctx.service.create_order(LEO, "v1", VehicleType.BIKE, "triana", OrderReason.BREAKDOWN)
        except OrderAlreadyOpen:
            return None
    with ThreadPoolExecutor(8) as hilos:
        ganadoras = [o for o in hilos.map(intentar, range(8)) if o]
    assert len(ganadoras) == 1 and len(ctx.events()) == 1


def test_listar_filtra_y_ordena_de_nueva_a_vieja(ctx):
    a, b = abrir(ctx, "v1"), abrir(ctx, "v2")
    retirada = avanzar(ctx, abrir(ctx, "v3"), OrderStatus.WITHDRAWN)
    ids = [o.order_id for o in ctx.service.list_orders(LEO).orders]
    assert ids.index(b.order_id) < ids.index(a.order_id)
    assert ctx.service.list_orders(LEO, status=OrderStatus.WITHDRAWN).orders == [retirada]
    assert ctx.service.list_orders(LEO, vehicle_id="v1").orders == [a]
    assert ctx.service.list_orders(LEO, status=OrderStatus.WITHDRAWN, vehicle_id="v1").orders == []


@pytest.mark.parametrize("por_consulta", [1, 2, 100])  # que DynamoDB pagine por dentro no debe notarse
def test_paginar_recorre_todo_sin_repetir(ctx, monkeypatch, por_consulta):
    monkeypatch.setattr(dynamodb_repository, "_LEIDOS_POR_CONSULTA", por_consulta)
    esperadas = [abrir(ctx, f"v{i}").order_id for i in range(5)][::-1]
    vistas, cursor, paginas = [], None, 0
    while paginas == 0 or cursor:
        pagina = ctx.service.list_orders(LEO, status=OrderStatus.CREATED, limit=2, cursor=cursor)
        vistas += [o.order_id for o in pagina.orders]
        cursor, paginas = pagina.next_cursor, paginas + 1
    assert vistas == esperadas and paginas == 3


def test_pagina_exacta_no_anuncia_otra(ctx):
    abrir(ctx, "v1"), abrir(ctx, "v2")
    assert ctx.service.list_orders(LEO, limit=2).next_cursor is None


def test_ciclo_completo_con_sus_eventos(ctx):
    order = abrir(ctx)
    retirada = avanzar(ctx, order, OrderStatus.WITHDRAWN)
    assert retirada.task is None
    ctx.clock.advance(timedelta(seconds=1))  # los eventos tienen resolución de segundos
    en_curso = ctx.service.start_task(LEO, order.order_id, TaskKind.REPAIR, "rueda pinchada")
    task = en_curso.task
    assert (en_curso.status, task.kind, task.status, task.started_by, task.started_at, task.completed_at) == (
        OrderStatus.IN_PROGRESS, TaskKind.REPAIR, TaskStatus.IN_PROGRESS, "leo", en_curso.updated_at, None)
    ctx.clock.advance(timedelta(minutes=30))
    completada = ctx.service.complete(LEO, order.order_id)
    assert completada.task == replace(task, status=TaskStatus.COMPLETED, completed_at=ctx.clock.now())
    devuelta = avanzar(ctx, order, OrderStatus.RETURNED)
    assert devuelta == replace(completada, status=OrderStatus.RETURNED, updated_at=ctx.clock.now())
    assert ctx.service.get_order(LEO, order.order_id) == devuelta

    eventos = ctx.events()
    assert [e.event_type for e in eventos] == ["MaintenanceOrderCreated", "VehicleWithdrawnForMaintenance",
                                               "MaintenanceTaskStarted", "MaintenanceCompleted",
                                               "VehicleReturnedToService"]
    comunes = {"order_id": order.order_id, "vehicle_id": "v1", "vehicle_type": "scooter", "zone_id": "triana"}
    tarea = {"task_id": task.task_id, "task_kind": "REPAIR"}  # sin la descripción, que es texto libre
    assert [e.data for e in eventos[1:]] == [comunes, comunes | tarea, comunes | tarea, comunes]
    assert all(e.timestamp.startswith("2026-01-01") for e in eventos)


def test_devolver_al_servicio_libera_el_vehiculo(ctx):
    order = abrir(ctx)
    for estado in (OrderStatus.WITHDRAWN, OrderStatus.IN_PROGRESS, OrderStatus.COMPLETED):
        avanzar(ctx, order, estado)
        with pytest.raises(OrderAlreadyOpen):
            abrir(ctx)
    avanzar(ctx, order, OrderStatus.RETURNED)
    nueva = abrir(ctx)
    assert nueva.order_id != order.order_id
    assert [o.order_id for o in ctx.service.list_orders(LEO, vehicle_id="v1").orders] == [nueva.order_id,
                                                                                          order.order_id]


ACCIONES = {
    OrderStatus.WITHDRAWN: lambda ctx, order_id: ctx.service.withdraw(LEO, order_id),
    OrderStatus.IN_PROGRESS: lambda ctx, order_id: ctx.service.start_task(LEO, order_id, TaskKind.REVIEW),
    OrderStatus.COMPLETED: lambda ctx, order_id: ctx.service.complete(LEO, order_id),
    OrderStatus.RETURNED: lambda ctx, order_id: ctx.service.return_to_service(LEO, order_id),
}


@pytest.mark.parametrize("estado", list(OrderStatus))
def test_cada_accion_solo_desde_su_estado(ctx, estado):
    """Desde cada estado, solo vale la acción que lleva al siguiente; el resto no cambia nada."""
    order = abrir(ctx)
    if estado is not OrderStatus.CREATED:
        order = avanzar(ctx, order, estado)
    siguiente = {OrderStatus.CREATED: OrderStatus.WITHDRAWN, OrderStatus.WITHDRAWN: OrderStatus.IN_PROGRESS,
                 OrderStatus.IN_PROGRESS: OrderStatus.COMPLETED, OrderStatus.COMPLETED: OrderStatus.RETURNED}
    eventos = len(ctx.events())
    for destino, accion in ACCIONES.items():
        if destino is not siguiente.get(estado):
            with pytest.raises(InvalidTransition):
                accion(ctx, order.order_id)
    assert ctx.service.get_order(LEO, order.order_id) == order
    assert len(ctx.events()) == eventos


def test_dos_retiradas_simultaneas_solo_gana_una(ctx):
    order = abrir(ctx)

    def intentar(_):
        try:
            return ctx.service.withdraw(LEO, order.order_id)
        except (InvalidTransition, ConcurrentUpdate):
            return None
    with ThreadPoolExecutor(8) as hilos:
        ganadoras = [o for o in hilos.map(intentar, range(8)) if o]
    assert len(ganadoras) == 1
    assert [e.event_type for e in ctx.events()].count("VehicleWithdrawnForMaintenance") == 1


def test_transicion_sobre_una_orden_que_cambio_a_la_vez(ctx):
    """Leída antes de que otra petición la retirara: no se guarda nada."""
    order = abrir(ctx)
    retirada = avanzar(ctx, order, OrderStatus.WITHDRAWN)
    evento = new_event("VehicleWithdrawnForMaintenance", "maintenance", {})
    with pytest.raises(ConcurrentUpdate):
        ctx.repository.save_transition(replace(retirada, updated_at=ctx.clock.now()), OrderStatus.CREATED, evento)
    assert ctx.service.get_order(LEO, order.order_id) == retirada
    assert len(ctx.events()) == 2


def test_orden_inexistente(ctx):
    for llamada in [lambda: ctx.service.get_order(LEO, "nada")] + [
            (lambda a=accion: a(ctx, "nada")) for accion in ACCIONES.values()]:
        with pytest.raises(OrderNotFound):
            llamada()


def test_solo_mantenimiento_y_admin(ctx):
    order = abrir(ctx)
    ana = Actor("ana", "user", AHORA)
    llamadas = [lambda: ctx.service.create_order(ana, "v2", VehicleType.BIKE, "z", OrderReason.BREAKDOWN),
                lambda: ctx.service.get_order(ana, order.order_id), lambda: ctx.service.list_orders(ana),
                lambda: ctx.service.withdraw(ana, order.order_id),
                lambda: ctx.service.start_task(ana, order.order_id, TaskKind.REPAIR),
                lambda: ctx.service.complete(ana, order.order_id),
                lambda: ctx.service.return_to_service(ana, order.order_id)]
    for llamada in llamadas:
        with pytest.raises(Forbidden):
            llamada()
    assert ctx.service.get_order(LEO, order.order_id) == order
    admin = Actor("root", "admin", AHORA)
    assert ctx.service.withdraw(admin, order.order_id).status is OrderStatus.WITHDRAWN
