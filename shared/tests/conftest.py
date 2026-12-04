import pytest

from urbanmove_shared.adapters.memory.s3_store import InMemoryObjectStore
from urbanmove_shared.adapters.memory.sqs_consumer import InMemoryBus
from urbanmove_shared.logging import set_correlation_id


@pytest.fixture(autouse=True)
def _correlation_id_limpio():
    """Se resetea el ID"""
    set_correlation_id(None)  # genera un UUID nuevo
    yield


@pytest.fixture
def store():
    return InMemoryObjectStore()


@pytest.fixture
def bus():
    return InMemoryBus()
