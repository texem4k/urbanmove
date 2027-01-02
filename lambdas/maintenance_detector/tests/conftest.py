import logging
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[3]
LAMBDA = RAIZ / "lambdas" / "maintenance_detector"
for ruta in (RAIZ, RAIZ / "shared", LAMBDA):
    sys.path.insert(0, str(ruta))


@pytest.fixture
def handler():
    """El módulo recién cargado, como en un arranque en frío. Por su ruta: todas las Lambdas tienen un `handler.py`."""
    spec = spec_from_file_location("maintenance_detector_handler", LAMBDA / "handler.py")
    modulo = module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture(autouse=True)
def logging_intacto():
    """`handler.build` cambia el logging de todo el proceso: se restaura."""
    raiz = logging.getLogger()
    handlers, nivel = raiz.handlers[:], raiz.level
    yield
    raiz.handlers, raiz.level = handlers, nivel
