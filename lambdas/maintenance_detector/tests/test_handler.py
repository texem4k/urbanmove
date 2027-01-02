"""La configuración de L2 y su punto de entrada. Las llamadas de verdad están en `test_end_to_end.py`."""
import pytest

from urbanmove_shared.adapters import factory
from urbanmove_shared.adapters.aws.dynamodb_processed_events import DynamoProcessedEvents
from urbanmove_shared.adapters.memory.clock import SystemClock
from urbanmove_shared.service_token import ServiceTokenVerifier

ENV = {"BACKEND": "memory", "DETECTOR_TOKEN_KEY": "d" * 32, "MAINTENANCE_URL": "http://maintenance:8000"}
AWS = ENV | {"BACKEND": "aws", "ENVIRONMENT": "dev", "RESOURCE_PREFIX": "um-t-"}


@pytest.fixture(autouse=True)
def memoria_limpia():
    factory.reset_memory_bus()
    yield
    factory.reset_memory_bus()


@pytest.mark.parametrize("env", [
    ENV | {"BACKEND": ""}, ENV | {"DETECTOR_TOKEN_KEY": ""}, ENV | {"DETECTOR_TOKEN_KEY": "corta"},
    ENV | {"MAINTENANCE_URL": ""}, ENV | {"MAINTENANCE_URL": "http://maintenance/maintenance/orders"},
    AWS | {"ENVIRONMENT": ""}, AWS | {"DETECTOR_TOKEN_KEY": "detector-solo-para-desarrollo-local-no-usar-en-aws"}])
def test_no_arranca_mal_configurada(handler, env):
    with pytest.raises(ValueError) as error:
        handler.build(env)
    assert not env["DETECTOR_TOKEN_KEY"] or env["DETECTOR_TOKEN_KEY"] not in str(error.value)


def test_firma_un_token_nuevo_en_cada_llamada(handler, monkeypatch):
    """Con el emisor y la clave que comprueba Mantenimiento."""
    creados = []
    monkeypatch.setattr(handler, "HttpMaintenance", lambda url, cabeceras: creados.append((url, cabeceras)))
    monkeypatch.setattr(handler.ServiceTokenSigner, "sign", _contar(handler.ServiceTokenSigner.sign, firmas := []))
    handler.build(ENV)
    [(url, cabeceras)] = creados
    assert url == ENV["MAINTENANCE_URL"]
    for _ in range(2):
        [(nombre, token)] = cabeceras().items()
        assert nombre == "X-Service-Token"
        ServiceTokenVerifier("d" * 32, "urbanmove-maintenance-detector", SystemClock()).verify(token)
    assert len(firmas) == 2


def _contar(funcion, llamadas):
    def envoltorio(*args):
        llamadas.append(1)
        return funcion(*args)
    return envoltorio


def test_en_aws_usa_su_tabla_de_eventos_procesados(handler, monkeypatch):
    pedidas = []
    construir = handler.build_processed_events
    monkeypatch.setattr(handler, "build_processed_events", lambda *args: pedidas.append(args[1:]) or construir(*args))
    processed, _, _ = handler.build(AWS)
    assert isinstance(processed, DynamoProcessedEvents)
    assert pedidas == [("um-t-maintenance-detector", 60)]


def test_las_dependencias_se_crean_una_vez(handler, monkeypatch):
    creadas = []
    monkeypatch.setattr(handler, "build", lambda env: creadas.append(1) or (None, None, _SinMetricas()))
    for _ in range(2):
        assert handler.lambda_handler({"Records": []}, None) == {"batchItemFailures": []}
    assert len(creadas) == 1


def test_si_la_configuracion_falla_se_reintenta_en_la_siguiente(handler, monkeypatch):
    """La ejecución falla, así que los mensajes vuelven a la cola."""
    for nombre, valor in (ENV | {"MAINTENANCE_URL": ""}).items():
        monkeypatch.setenv(nombre, valor)
    with pytest.raises(ValueError):
        handler.lambda_handler({"Records": []}, None)
    monkeypatch.setenv("MAINTENANCE_URL", ENV["MAINTENANCE_URL"])
    assert handler.lambda_handler({"Records": []}, None) == {"batchItemFailures": []}


class _SinMetricas:
    def emit(self, *_):
        raise AssertionError("un lote vacío no emite métricas")
