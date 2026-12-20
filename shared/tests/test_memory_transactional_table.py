"""InMemoryTransactionalTable: lecturas, tipos admitidos, publicación del outbox y varios hilos.

El comportamiento común con DynamoDB (condiciones, rollback) está en test_transactions.py.
"""
import threading
from datetime import datetime, timezone

import pytest

from urbanmove_shared.adapters import factory
from urbanmove_shared.adapters.memory.outbox_table import InMemoryTransactionalTable
from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.envelope import new_event
from urbanmove_shared.outbox import build_outbox_item, transact_with_event
from urbanmove_shared.transactions import (ConditionCheck, Delete, Put, TransactionalTable, TransactionCanceled,
                                           Update)

AHORA = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_cumple_el_protocolo():
    assert isinstance(InMemoryTransactionalTable(), TransactionalTable)


def test_un_adaptador_sin_get_no_cumple():
    class SoloEscribe:
        def transact_write(self, ops): ...

    assert not isinstance(SoloEscribe(), TransactionalTable)


# --- get ---

def test_get_devuelve_none_si_no_existe():
    assert InMemoryTransactionalTable().get("A", "B") is None


def test_get_devuelve_una_copia():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "n": 1})])
    leido = tabla.get("A", "B")
    leido["n"] = 2
    assert tabla.get("A", "B") == {"PK": "A", "SK": "B", "n": 1}


def test_get_ve_la_ultima_escritura():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "status": "ACTIVE"})])
    tabla.transact_write([Update("A", "B", {"status": "RELEASED"}, expect={"status": "ACTIVE"})])
    assert tabla.get("A", "B")["status"] == "RELEASED"


# --- tipos ---

@pytest.mark.parametrize("valor", [None, True, 1.5, {"a": 1}, ["a"], b"x"])
def test_put_rechaza_tipos_no_admitidos(valor):
    tabla = InMemoryTransactionalTable()
    with pytest.raises(ValueError, match="'x'"):
        tabla.transact_write([Put({"PK": "A", "SK": "B", "x": valor})])
    assert tabla.get("A", "B") is None


@pytest.mark.parametrize("op", [
    Update("A", "B", {"x": None}),
    Update("A", "B", {"x": "ok"}, expect={"x": False}),
    Delete("A", "B", expect={"x": 1.0}),
    ConditionCheck("A", "B", expect={"x": None}),
])
def test_rechaza_tipos_no_admitidos_en_set_y_expect(op):
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "x": "ok"})])
    with pytest.raises(ValueError):
        tabla.transact_write([op])
    assert tabla.get("A", "B") == {"PK": "A", "SK": "B", "x": "ok"}


def test_rechaza_pk_que_no_es_texto():
    with pytest.raises(ValueError):
        InMemoryTransactionalTable().transact_write([Update(1, "B", {"x": "y"})])


def test_un_tipo_invalido_no_deja_nada_escrito():
    tabla = InMemoryTransactionalTable()
    with pytest.raises(ValueError):
        tabla.transact_write([Put({"PK": "A", "SK": "B"}), Put({"PK": "C", "SK": "D", "x": None})])
    assert tabla.get("A", "B") is None
    assert tabla.stream == []


def test_acepta_texto_y_enteros():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "s": "", "n": 0, "neg": -3})])
    assert tabla.get("A", "B")["neg"] == -3


# --- publisher ---

def test_sin_publisher_el_evento_solo_queda_en_la_tabla(bus):
    tabla = InMemoryTransactionalTable()
    e = new_event("X", "s", {})
    transact_with_event(tabla, [Put({"PK": "A", "SK": "B"})], "domain", e, AHORA)
    assert tabla.get(f"OUTBOX#{e.event_id}", "EVENT") is not None
    assert bus.published == []


def test_con_publisher_publica_el_outbox_al_confirmar(bus):
    tabla = InMemoryTransactionalTable(publisher=bus)
    e = new_event("UserRegistered", "identity", {"user_ref": "u1"})
    transact_with_event(tabla, [Put({"PK": "A", "SK": "B"})], "interactions", e, AHORA)
    assert bus.published == [("interactions", e)]
    assert [d.envelope for d in bus.poll()] == [e]


def test_con_publisher_no_publica_si_se_cancela(bus):
    tabla = InMemoryTransactionalTable(publisher=bus)
    tabla.transact_write([Put({"PK": "LOCK#v1", "SK": "LOCK"})])
    with pytest.raises(TransactionCanceled):
        transact_with_event(tabla, [Put({"PK": "LOCK#v1", "SK": "LOCK"}, if_not_exists=True)],
                            "domain", new_event("X", "s", {}), AHORA)
    assert bus.published == []


def test_con_publisher_no_publica_entidades_y_respeta_el_orden(bus):
    tabla = InMemoryTransactionalTable(publisher=bus)
    e1, e2 = new_event("A", "s", {}), new_event("B", "s", {})
    tabla.transact_write([Put({"PK": "X", "SK": "Y"}), Put(build_outbox_item("domain", e1, AHORA)),
                          Put(build_outbox_item("platform", e2, AHORA))])
    tabla.transact_write([Update("X", "Y", {"n": 1})])
    assert bus.published == [("domain", e1), ("platform", e2)]


# --- varios hilos ---

def test_varios_hilos_solo_uno_toma_el_cerrojo():
    tabla, ganadores = InMemoryTransactionalTable(), []
    barrera = threading.Barrier(20)

    def reservar(i):
        barrera.wait()
        try:
            tabla.transact_write([Put({"PK": f"RES#{i}", "SK": "META"}),
                                  Put({"PK": "LOCK#v1", "SK": "LOCK", "owner": str(i)}, if_not_exists=True)])
            ganadores.append(i)
        except TransactionCanceled:
            pass

    hilos = [threading.Thread(target=reservar, args=(i,)) for i in range(20)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert len(ganadores) == 1
    assert tabla.get("LOCK#v1", "LOCK")["owner"] == str(ganadores[0])
    assert sum(1 for pk, _ in tabla.items if pk.startswith("RES#")) == 1


def test_varios_hilos_con_version_no_pierden_escrituras():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "C", "SK": "C", "version": 0})])

    def sumar():
        hechas = 0
        while hechas < 50:
            version = tabla.get("C", "C")["version"]
            try:
                tabla.transact_write([Update("C", "C", {"version": version + 1}, expect={"version": version})])
                hechas += 1
            except TransactionCanceled:
                pass  # otro hilo escribió antes: se vuelve a leer

    hilos = [threading.Thread(target=sumar) for _ in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert tabla.get("C", "C")["version"] == 400


# --- factory ---

MEMORIA = Settings.from_env({"BACKEND": "memory"})


@pytest.fixture
def factory_limpia():
    factory.reset_memory_bus()
    yield
    factory.reset_memory_bus()


def test_factory_una_tabla_por_nombre(factory_limpia):
    a = factory.build_transactional_table(MEMORIA, "um-identity")
    assert factory.build_transactional_table(MEMORIA, "um-identity") is a
    assert factory.build_transactional_table(MEMORIA, "um-profiles") is not a
    assert isinstance(a, TransactionalTable)


def test_factory_reset_vacia_las_tablas(factory_limpia):
    a = factory.build_transactional_table(MEMORIA, "t")
    factory.reset_memory_bus()
    assert factory.build_transactional_table(MEMORIA, "t") is not a


def test_factory_el_outbox_llega_al_consumidor(factory_limpia):
    tabla = factory.build_transactional_table(MEMORIA, "t")
    e = new_event("X", "s", {})
    transact_with_event(tabla, [Put({"PK": "A", "SK": "B"})], "domain", e, AHORA)
    assert [d.envelope for d in factory.build_consumer(MEMORIA, "q").poll()] == [e]


def test_factory_exige_nombre(factory_limpia):
    with pytest.raises(ConfigError):
        factory.build_transactional_table(MEMORIA, "")
