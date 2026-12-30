"""Reglas de negocio y repositorios: cada test se ejecuta en memoria y contra DynamoDB (moto)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from services.maintenance.adapters.aws import dynamodb_repository
from services.maintenance.domain.errors import (ConcurrentUpdate, Forbidden, InvalidTransition, OrderAlreadyOpen,
                                                OrderNotFound, RepairNotAllowed, TaskChanged, VehicleNotFound,
                                                VehicleNotWithdrawable)
from services.maintenance.domain.model import (OrderReason, OrderStatus, MaintenanceTask, TaskResult, TaskStatus,
                                               VehicleState, VehicleType)
from urbanmove_shared.envelope import new_event
from urbanmove_shared.ports import Actor

AHORA = datetime(2026, 1, 1, tzinfo=timezone.utc)
LEO = Actor("leo", "maintenance", AHORA)


def abrir(ctx, vehicle_id="v1", **cambios):
    datos = {"vehicle_type": VehicleType.SCOOTER, "zone_id": "triana", "reason": OrderReason.LOW_BATTERY} | cambios
    ctx.clock.advance(timedelta(seconds=1))
    return ctx.service.create_order(LEO, vehicle_id, **datos)


def verificar(ctx, order_id, result=TaskResult.OK, notes=None):
    """Verifica la tarea que tenga ahora la orden."""
    task_id = ctx.service.get_order(LEO, order_id).task.task_id
    return ctx.service.complete(LEO, order_id, task_id, result, notes)


def avanzar(ctx, order, hasta):
    """Lleva la orden por el ciclo, desde su estado actual hasta `hasta`."""
    order = ctx.service.get_order(LEO, order.order_id)
    pasos = {OrderStatus.WITHDRAWN: lambda: ctx.service.withdraw(LEO, order.order_id),
             OrderStatus.IN_PROGRESS: lambda: ctx.service.start_task(LEO, order.order_id),
             OrderStatus.COMPLETED: lambda: verificar(ctx, order.order_id),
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
                           "zone_id": "triana", "user_ref": "leo", "reason": "LOW_BATTERY"}


def test_una_sola_orden_abierta_por_vehiculo(ctx):
    primera = abrir(ctx, "v1")
    with pytest.raises(OrderAlreadyOpen) as error:
        abrir(ctx, "v1", reason=OrderReason.BREAKDOWN)
    assert error.value.order_id == primera.order_id
    assert len(ctx.events()) == 1
    assert ctx.service.list_orders(LEO).orders == [primera]
    abrir(ctx, "v2")


def _sin_hilos_en_moto(request) -> None:
    """moto no es seguro con varios hilos: a veces deja ganar a dos y otras falla por dentro
    ("dictionary changed size during iteration"). En DynamoDB real solo gana una; aquí lo prueba la
    tabla en memoria, que tiene candado. La condición en secuencia sí se prueba también contra moto.
    """
    if request.node.callspec.params["ctx"] == "dynamodb":
        pytest.skip("moto no admite escrituras concurrentes desde varios hilos")


def test_dos_altas_simultaneas_solo_gana_una(ctx, request):
    _sin_hilos_en_moto(request)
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
    order = abrir(ctx, reason=OrderReason.BREAKDOWN)
    retirada = avanzar(ctx, order, OrderStatus.WITHDRAWN)
    assert retirada.task is None
    ctx.clock.advance(timedelta(seconds=1))  # los eventos tienen resolución de segundos
    en_curso = ctx.service.start_task(LEO, order.order_id, "rueda pinchada")
    task = en_curso.task
    assert (en_curso.status, task.kind, task.status, task.started_by, task.started_at, task.completed_at,
            task.result, task.verified_by) == (OrderStatus.IN_PROGRESS, MaintenanceTask.REPAIR, TaskStatus.IN_PROGRESS,
                                               "leo", en_curso.updated_at, None, None, None)
    ctx.clock.advance(timedelta(minutes=30))
    completada = ctx.service.complete(LEO, order.order_id, task.task_id, TaskResult.OK, "rueda nueva")
    assert completada.status is OrderStatus.COMPLETED
    assert completada.task == replace(task, status=TaskStatus.COMPLETED, completed_at=ctx.clock.now(),
                                      result=TaskResult.OK, verified_by="leo", notes="rueda nueva")
    assert ctx.service.get_order(LEO, order.order_id) == completada
    devuelta = avanzar(ctx, order, OrderStatus.RETURNED)
    assert devuelta == replace(completada, status=OrderStatus.RETURNED, updated_at=ctx.clock.now(), returned_by="leo")
    assert ctx.service.get_order(LEO, order.order_id) == devuelta

    eventos = ctx.events()
    assert [e.event_type for e in eventos] == ["MaintenanceOrderCreated", "VehicleWithdrawnForMaintenance",
                                               "MaintenanceTaskStarted", "MaintenanceCompleted",
                                               "VehicleReturnedToService"]
    comunes = {"order_id": order.order_id, "vehicle_id": "v1", "vehicle_type": "scooter", "zone_id": "triana",
               "user_ref": "leo"}
    tarea = {"task_id": task.task_id, "task_type": "REPAIR"}  # sin la descripción ni las notas, que son texto libre
    assert [e.data for e in eventos[1:]] == [comunes, comunes | tarea,
                                             comunes | tarea | {"reason": "BREAKDOWN"}, comunes]
    assert all(e.timestamp.startswith("2026-01-01") for e in eventos)


def test_se_sabe_quien_hace_cada_paso(ctx):
    order_id = abrir(ctx).order_id
    ana, bea, carlos, dani = [Actor(n, "maintenance", AHORA) for n in ("ana", "bea", "carlos", "dani")]
    pasos = [lambda: ctx.service.withdraw(ana, order_id), lambda: ctx.service.start_task(bea, order_id),
             lambda: ctx.service.complete(carlos, order_id, ctx.service.get_order(LEO, order_id).task.task_id,
                                          TaskResult.OK),
             lambda: ctx.service.return_to_service(dani, order_id)]
    for paso in pasos:
        ctx.clock.advance(timedelta(seconds=1))
        paso()
    order = ctx.service.get_order(LEO, order_id)
    assert (order.created_by, order.withdrawn_by, order.task.started_by, order.task.verified_by, order.completed_by,
            order.returned_by) == ("leo", "ana", "bea", "carlos", "carlos", "dani")
    assert [e.data["user_ref"] for e in ctx.events()] == ["leo", "ana", "bea", "carlos", "dani"]


@pytest.mark.parametrize("estado", list(VehicleState))
def test_solo_se_retira_un_vehiculo_libre(ctx, estado):
    order = abrir(ctx)
    ctx.vehicles.states["v1"] = estado
    if estado in (VehicleState.AVAILABLE, VehicleState.LOW_BATTERY):
        assert ctx.service.withdraw(LEO, order.order_id).status is OrderStatus.WITHDRAWN
        return
    with pytest.raises(VehicleNotWithdrawable):
        ctx.service.withdraw(LEO, order.order_id)
    assert ctx.service.get_order(LEO, order.order_id) == order
    assert len(ctx.events()) == 1
    ctx.vehicles.states["v1"] = VehicleState.AVAILABLE  # cuando queda libre, la misma orden sirve
    assert ctx.service.withdraw(LEO, order.order_id).status is OrderStatus.WITHDRAWN


def test_no_se_retira_un_vehiculo_que_no_existe(ctx):
    order = abrir(ctx)
    ctx.vehicles.states["v1"] = None
    with pytest.raises(VehicleNotFound):
        ctx.service.withdraw(LEO, order.order_id)
    assert ctx.service.get_order(LEO, order.order_id) == order


@pytest.mark.parametrize("reason, kind", [
    (OrderReason.LOW_BATTERY, MaintenanceTask.RECHARGE), (OrderReason.BREAKDOWN, MaintenanceTask.REPAIR),
    (OrderReason.REVIEW_DUE, MaintenanceTask.REVIEW)])
def test_el_motivo_decide_la_tarea(ctx, reason, kind):
    order = avanzar(ctx, abrir(ctx, reason=reason), OrderStatus.COMPLETED)
    assert order.task.kind is kind
    assert [e.data["task_type"] for e in ctx.events() if "task_type" in e.data] == [kind.value] * 2


def test_si_la_verificacion_falla_la_tarea_sigue_en_curso(ctx):
    order = avanzar(ctx, abrir(ctx), OrderStatus.IN_PROGRESS)
    eventos = len(ctx.events())
    for notas in ("no carga", "sigue sin cargar"):
        ctx.clock.advance(timedelta(seconds=1))
        fallida = verificar(ctx, order.order_id, TaskResult.FAILED, notas)
        assert fallida == replace(order, updated_at=ctx.clock.now(), task=replace(
            order.task, result=TaskResult.FAILED, verified_by="leo", notes=notas))
        assert ctx.service.get_order(LEO, order.order_id) == fallida
    with pytest.raises(InvalidTransition):
        ctx.service.return_to_service(LEO, order.order_id)
    assert len(ctx.events()) == eventos
    completada = verificar(ctx, order.order_id)
    assert (completada.status, completada.task.result, completada.task.notes) == (
        OrderStatus.COMPLETED, TaskResult.OK, None)
    assert ctx.service.get_order(LEO, order.order_id) == completada  # sin restos de las notas anteriores


@pytest.mark.parametrize("reason", [OrderReason.LOW_BATTERY, OrderReason.REVIEW_DUE])
def test_si_aparece_una_averia_la_tarea_pasa_a_reparacion(ctx, reason):
    order = avanzar(ctx, abrir(ctx, reason=reason), OrderStatus.IN_PROGRESS)
    with pytest.raises(RepairNotAllowed):  # sin verificar todavía
        ctx.service.switch_to_repair(LEO, order.order_id)
    verificar(ctx, order.order_id, TaskResult.FAILED, "freno roto")
    ctx.clock.advance(timedelta(seconds=1))
    reparacion = ctx.service.switch_to_repair(Actor("ana", "maintenance", AHORA), order.order_id)
    task = reparacion.task
    assert (reparacion.status, reparacion.reason, task.kind, task.status, task.started_by, task.started_at,
            task.description, task.result, task.verified_by, task.notes) == (
        OrderStatus.IN_PROGRESS, reason, MaintenanceTask.REPAIR, TaskStatus.IN_PROGRESS, "ana", ctx.clock.now(),
        "freno roto", None, None, None)
    assert task.task_id != order.task.task_id
    assert ctx.service.get_order(LEO, order.order_id) == reparacion
    evento = ctx.events()[-1]
    assert (evento.event_type, evento.data["task_id"], evento.data["task_type"]) == (
        "MaintenanceTaskStarted", task.task_id, "REPAIR")
    ctx.clock.advance(timedelta(seconds=1))
    verificar(ctx, order.order_id)
    assert (ctx.events()[-1].data["task_type"], ctx.events()[-1].data["reason"]) == ("REPAIR", reason.value)
    assert avanzar(ctx, order, OrderStatus.RETURNED).status is OrderStatus.RETURNED


def test_la_reparacion_puede_llevar_su_propia_descripcion(ctx):
    order = avanzar(ctx, abrir(ctx), OrderStatus.IN_PROGRESS)
    verificar(ctx, order.order_id, TaskResult.FAILED, "no carga")
    assert ctx.service.switch_to_repair(LEO, order.order_id, "cambiar batería").task.description == "cambiar batería"


def test_una_reparacion_no_pasa_a_reparacion(ctx):
    avanzar(ctx, abrir(ctx, reason=OrderReason.BREAKDOWN), OrderStatus.IN_PROGRESS)
    [order] = ctx.service.list_orders(LEO).orders
    fallida = verificar(ctx, order.order_id, TaskResult.FAILED)
    with pytest.raises(RepairNotAllowed):
        ctx.service.switch_to_repair(LEO, order.order_id)
    assert ctx.service.get_order(LEO, order.order_id) == fallida


def test_verificar_la_recarga_no_da_por_buena_la_reparacion(ctx):
    """Un reintento, o alguien con la pantalla sin actualizar."""
    order = avanzar(ctx, abrir(ctx), OrderStatus.IN_PROGRESS)
    verificar(ctx, order.order_id, TaskResult.FAILED)
    reparacion = ctx.service.switch_to_repair(LEO, order.order_id)
    with pytest.raises(TaskChanged):
        ctx.service.complete(LEO, order.order_id, order.task.task_id, TaskResult.OK)
    assert ctx.service.get_order(LEO, order.order_id) == reparacion


def test_cambios_simultaneos_sin_cambio_de_estado(ctx):
    """La orden sigue en IN_PROGRESS, así que el estado no basta para detectar el choque."""
    order = avanzar(ctx, abrir(ctx), OrderStatus.IN_PROGRESS)
    fallida = verificar(ctx, order.order_id, TaskResult.FAILED)
    eventos = len(ctx.events())
    correcta = replace(order, status=OrderStatus.COMPLETED, task=replace(order.task, result=TaskResult.OK))
    with pytest.raises(ConcurrentUpdate):
        ctx.repository.save_transition(correcta, order, new_event("MaintenanceCompleted", "maintenance", {}))
    with pytest.raises(ConcurrentUpdate):
        ctx.repository.save_transition(correcta, order)  # tampoco sin evento
    assert ctx.service.get_order(LEO, order.order_id) == fallida
    assert len(ctx.events()) == eventos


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


def test_se_puede_devolver_en_otra_zona(ctx):
    """P. ej., la batería baja salta en un viaje que acaba en otra zona."""
    order = avanzar(ctx, abrir(ctx, zone_id="triana"), OrderStatus.COMPLETED)
    ctx.clock.advance(timedelta(seconds=1))
    devuelta = ctx.service.return_to_service(LEO, order.order_id, "vegueta")
    assert devuelta == replace(order, status=OrderStatus.RETURNED, updated_at=ctx.clock.now(), returned_by="leo",
                               zone_id="vegueta")
    assert ctx.service.get_order(LEO, order.order_id) == devuelta
    assert [e.data["zone_id"] for e in ctx.events()] == ["triana"] * 4 + ["vegueta"]
    abrir(ctx, zone_id="vegueta")  # el vehículo admite una orden nueva


ACCIONES = {
    OrderStatus.WITHDRAWN: lambda ctx, order_id: ctx.service.withdraw(LEO, order_id),
    OrderStatus.IN_PROGRESS: lambda ctx, order_id: ctx.service.start_task(LEO, order_id),
    OrderStatus.COMPLETED: lambda ctx, order_id: ctx.service.complete(LEO, order_id, "nada", TaskResult.OK),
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
    if estado is not OrderStatus.IN_PROGRESS:
        with pytest.raises(InvalidTransition):
            ctx.service.switch_to_repair(LEO, order.order_id)
    assert ctx.service.get_order(LEO, order.order_id) == order
    assert len(ctx.events()) == eventos


def test_dos_retiradas_simultaneas_solo_gana_una(ctx, request):
    _sin_hilos_en_moto(request)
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
        ctx.repository.save_transition(replace(retirada, updated_at=ctx.clock.now()), order, evento)
    assert ctx.service.get_order(LEO, order.order_id) == retirada
    assert len(ctx.events()) == 2


def test_orden_inexistente(ctx):
    for llamada in [lambda: ctx.service.get_order(LEO, "nada")] + [
            (lambda a=accion: a(ctx, "nada")) for accion in ACCIONES.values()] + [
            lambda: ctx.service.switch_to_repair(LEO, "nada")]:
        with pytest.raises(OrderNotFound):
            llamada()


def test_solo_mantenimiento_y_admin(ctx):
    order = abrir(ctx)
    ana = Actor("ana", "user", AHORA)
    llamadas = [lambda: ctx.service.create_order(ana, "v2", VehicleType.BIKE, "z", OrderReason.BREAKDOWN),
                lambda: ctx.service.get_order(ana, order.order_id), lambda: ctx.service.list_orders(ana),
                lambda: ctx.service.withdraw(ana, order.order_id),
                lambda: ctx.service.start_task(ana, order.order_id),
                lambda: ctx.service.switch_to_repair(ana, order.order_id),
                lambda: ctx.service.complete(ana, order.order_id, "nada", TaskResult.OK),
                lambda: ctx.service.return_to_service(ana, order.order_id)]
    for llamada in llamadas:
        with pytest.raises(Forbidden):
            llamada()
    assert ctx.service.get_order(LEO, order.order_id) == order
    admin = Actor("root", "admin", AHORA)
    assert ctx.service.withdraw(admin, order.order_id).status is OrderStatus.WITHDRAWN
