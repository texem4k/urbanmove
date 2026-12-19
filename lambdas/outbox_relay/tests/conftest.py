import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
for ruta in (RAIZ / "shared", RAIZ / "lambdas" / "outbox_relay"):
    sys.path.insert(0, str(ruta))

import pytest

from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus


@pytest.fixture
def bus():
    return InMemoryBus()
