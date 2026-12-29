"""InMemoryTransactionalTable: lecturas, tipos admitidos, publicación del outbox y varios hilos.

El comportamiento común con DynamoDB (condiciones, rollback) está en test_transactions.py.
"""
import sys
import threading
from datetime import datetime, timezone
from enum import Enum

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
    with pytest.raises(ValueError, match="debe ser str o int"):
        tabla.transact_write([op])
    assert tabla.get("A", "B") == {"PK": "A", "SK": "B", "x": "ok"}


@pytest.mark.parametrize("op", [
    Put({"PK": 1, "SK": "B"}),
    Put({"PK": "A", "SK": 2}),
    Update(1, "B", {"x": "y"}),
    Update("A", 2, {"x": "y"}),
    Delete("A", None),
    ConditionCheck(None, "B"),
])
def test_rechaza_pk_o_sk_que_no_son_texto(op):
    with pytest.raises(ValueError, match="PK y SK"):
        InMemoryTransactionalTable().transact_write([op])


@pytest.mark.parametrize("op", [Put({"PK": "", "SK": "B"}), Put({"PK": "A", "SK": ""}),
                                Update("", "B", {"x": "y"}), ConditionCheck("A", "")])
def test_rechaza_pk_o_sk_vacias(op):
    with pytest.raises(ValueError, match="PK y SK"):
        InMemoryTransactionalTable().transact_write([op])


@pytest.mark.parametrize("item", [{"PK": "A"}, {"SK": "B"}, {}])
def test_put_sin_pk_o_sk_da_value_error(item):
    with pytest.raises(ValueError, match="debe tener PK y SK"):
        InMemoryTransactionalTable().transact_write([Put(item)])


class Estado(str, Enum):
    ACTIVO = "ACTIVE"


class Entero(int):
    pass


@pytest.mark.parametrize("valor", [Estado.ACTIVO, Entero(3)])
def test_rechaza_subclases_de_str_e_int(valor):
    """Se leerían de vuelta con otro tipo (y el stream guardaría 'Estado.ACTIVO')."""
    with pytest.raises(ValueError, match="debe ser str o int, no"):
        InMemoryTransactionalTable().transact_write([Put({"PK": "A", "SK": "B", "x": valor})])


@pytest.mark.parametrize("valor", [10 ** 38 + 1, -(10 ** 38 + 1), 10 ** 126])
def test_rechaza_numeros_que_no_caben_en_dynamodb(valor):
    with pytest.raises(ValueError, match="no cabe"):
        InMemoryTransactionalTable().transact_write([Put({"PK": "A", "SK": "B", "n": valor})])


@pytest.mark.parametrize("valor", [10 ** 38 - 1, -(10 ** 38 - 1), 10 ** 40, 10 ** 125])
def test_acepta_numeros_que_caben_en_dynamodb(valor):
    """38 cifras significativas; los ceros finales no cuentan."""
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "n": valor})])
    assert tabla.get("A", "B")["n"] == valor


def test_update_no_puede_cambiar_las_claves():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B"})])
    for clave in ("PK", "SK"):
        with pytest.raises(ValueError, match="no puede cambiar PK ni SK"):
            tabla.transact_write([Update("A", "B", {clave: "otro"})])
    assert tabla.get("A", "B") == {"PK": "A", "SK": "B"}


def test_update_sin_cambios_da_value_error():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B"})])
    with pytest.raises(ValueError, match="al menos un atributo"):
        tabla.transact_write([Update("A", "B", {})])


def test_update_valida_set_y_expect_por_separado():
    """Si un atributo está en los dos, se validan ambos valores (antes solo contaba el de expect)."""
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "B", "x": "ok"})])
    with pytest.raises(ValueError, match="debe ser str o int"):
        tabla.transact_write([Update("A", "B", {"x": None}, expect={"x": "ok"})])


def test_como_mucho_100_operaciones():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": f"A{i}", "SK": "B"}) for i in range(100)])
    with pytest.raises(ValueError, match="como mucho 100"):
        tabla.transact_write([Put({"PK": f"C{i}", "SK": "B"}) for i in range(101)])
    assert tabla.get("C0", "B") is None


def test_un_tipo_invalido_no_deja_nada_escrito():
    tabla = InMemoryTransactionalTable()
    with pytest.raises(ValueError, match="debe ser str o int"):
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
# Con el intervalo normal del GIL (5 ms) dos hilos casi nunca se cruzan dentro de transact_write,
# y estos tests pasarían aunque faltara el candado. Con el cambio de hilo casi continuo, sin
# candado fallan siempre.

@pytest.fixture
def cambio_de_hilo_continuo():
    anterior = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(anterior)


def _ejecutar_en_hilos(hilos: list[threading.Thread]) -> None:
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=30)
    assert not any(h.is_alive() for h in hilos), "algún hilo no terminó"


@pytest.mark.usefixtures("cambio_de_hilo_continuo")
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

    _ejecutar_en_hilos([threading.Thread(target=reservar, args=(i,), daemon=True) for i in range(20)])
    assert len(ganadores) == 1
    assert tabla.get("LOCK#v1", "LOCK")["owner"] == str(ganadores[0])
    assert sum(1 for pk, _ in tabla.items if pk.startswith("RES#")) == 1


@pytest.mark.usefixtures("cambio_de_hilo_continuo")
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

    _ejecutar_en_hilos([threading.Thread(target=sumar, daemon=True) for _ in range(8)])
    assert tabla.get("C", "C")["version"] == 400


# --- factory (conftest.py la deja vacía antes de cada test) ---

MEMORIA = Settings.from_env({"BACKEND": "memory"})


def test_factory_una_tabla_por_nombre():
    a = factory.build_transactional_table(MEMORIA, "um-identity")
    assert factory.build_transactional_table(MEMORIA, "um-identity") is a
    assert factory.build_transactional_table(MEMORIA, "um-profiles") is not a
    assert isinstance(a, TransactionalTable)


def test_factory_reset_vacia_las_tablas():
    a = factory.build_transactional_table(MEMORIA, "t")
    factory.reset_memory_bus()
    assert factory.build_transactional_table(MEMORIA, "t") is not a


def test_factory_el_outbox_llega_al_consumidor():
    tabla = factory.build_transactional_table(MEMORIA, "t")
    e = new_event("X", "s", {})
    transact_with_event(tabla, [Put({"PK": "A", "SK": "B"})], "domain", e, AHORA)
    assert [d.envelope for d in factory.build_consumer(MEMORIA, "q").poll()] == [e]


def test_factory_exige_nombre():
    with pytest.raises(ConfigError):
        factory.build_transactional_table(MEMORIA, "")


def test_scan_devuelve_copias_de_todos_los_items():
    tabla = InMemoryTransactionalTable()
    tabla.transact_write([Put({"PK": "A", "SK": "1", "n": 1}), Put({"PK": "B", "SK": "1", "n": 2})])
    items = tabla.scan()
    assert items == [{"PK": "A", "SK": "1", "n": 1}, {"PK": "B", "SK": "1", "n": 2}]
    items[0]["n"] = 99
    assert tabla.get("A", "1")["n"] == 1
