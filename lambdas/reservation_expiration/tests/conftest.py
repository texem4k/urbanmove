import logging

import pytest


@pytest.fixture(autouse=True)
def logging_intacto():
    """`handler.build` cambia el logging de todo el proceso (`configure_logging` y el nivel de httpx): se restaura."""
    raiz, httpx_ = logging.getLogger(), logging.getLogger("httpx")
    handlers, nivel, nivel_httpx = raiz.handlers[:], raiz.level, httpx_.level
    yield
    raiz.handlers, raiz.level = handlers, nivel
    httpx_.setLevel(nivel_httpx)
