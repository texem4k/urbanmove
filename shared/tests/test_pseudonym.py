"""Tests de la seudonimización."""
import pytest

from urbanmove_shared.pseudonym import pseudonymize, user_ref

CLAVE = "k" * 32


def test_es_estable_y_no_contiene_el_identificador():
    assert user_ref("ana-123", CLAVE) == user_ref("ana-123", CLAVE)
    assert "ana-123" not in user_ref("ana-123", CLAVE)


def test_valor_fijo():
    """Si cambia, los seudónimos ya guardados dejarían de corresponder a su usuario."""
    assert user_ref("ana-123", CLAVE) == "d6b6f1cf66975821b122923a3b08cf9bf773b00010a179c832aa1bf91e8f1ee9"


def test_depende_del_identificador_de_la_clave_y_del_contexto():
    base = pseudonymize("x", CLAVE, "user")
    assert base != pseudonymize("y", CLAVE, "user")
    assert base != pseudonymize("x", "z" * 32, "user")
    assert base != pseudonymize("x", CLAVE, "email")


def test_rechaza_clave_corta_sin_mostrarla():
    with pytest.raises(ValueError) as e:
        user_ref("x", "corta-secreta")
    assert "corta-secreta" not in str(e.value)


@pytest.mark.parametrize("valor, contexto", [("", "user"), ("x", "")])
def test_rechaza_vacios(valor, contexto):
    with pytest.raises(ValueError):
        pseudonymize(valor, CLAVE, contexto)
