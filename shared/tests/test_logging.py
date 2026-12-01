"""Tests de logging.py: comprueban el JSON producido, sin AWS."""
import io
import json
import logging

from urbanmove_shared.config import Settings
from urbanmove_shared.logging import (
    JsonFormatter, configure_logging, get_logger, redact, set_correlation_id,
)


def _linea(mensaje="hola", **extra):
    """Pasa un registro por el formateador y devuelve el JSON ya convertido en dict."""
    registro = logging.LogRecord("test", logging.INFO, __file__, 1, mensaje, (), None)
    registro.__dict__.update(extra)
    return json.loads(JsonFormatter("rides", "local").format(registro))


def test_campos_basicos_y_correlation_id():
    cid = set_correlation_id("abc-123")
    d = _linea("viaje iniciado", ride_id="r1")
    assert d["message"] == "viaje iniciado"
    assert d["service"] == "rides" and d["environment"] == "local"
    assert d["correlation_id"] == cid == "abc-123"
    assert d["ride_id"] == "r1"
    assert d["level"] == "INFO"


def test_redact_oculta_claves_sensibles_anidadas():
    original = {"user": {"Email": "a@b.com", "name": "ana"}, "headers": [{"Authorization": "Bearer x"}],
                "access_token": "t", "password": "p", "ok": 1}
    r = redact(original)
    assert r["user"] == {"Email": "***", "name": "ana"}
    assert r["headers"][0]["Authorization"] == "***"
    assert r["access_token"] == r["password"] == "***"
    assert r["ok"] == 1
    assert original["password"] == "p"  # no modifica el original


def test_el_formateador_no_filtra_secretos():
    d = _linea("login", password="secreto", detalle={"token": "abc"}, dni="12345678A", nie="Y1234567Z")
    assert d["password"] == "***"
    assert d["detalle"]["token"] == "***"
    assert d["dni"] == "***"
    assert d["nie"] == "***"


def test_configure_logging_escribe_json_en_stdout(capsys):
    configure_logging(Settings.from_env({"SERVICE_NAME": "zones", "LOG_LEVEL": "INFO"}))
    get_logger("x").info("zona creada", extra={"zone_id": "z1"})
    d = json.loads(capsys.readouterr().out.strip())
    assert d["service"] == "zones" and d["zone_id"] == "z1"


def test_scrub_en_mensaje_y_valores():
    d = _linea("login de ana@x.com con password=abc123 y Bearer eyJ.abc.def", nota="contacto: bob@y.org")
    assert "ana@x.com" not in json.dumps(d) and "abc123" not in json.dumps(d)
    assert "eyJ.abc.def" not in json.dumps(d) and "bob@y.org" not in json.dumps(d)


def test_excepcion_se_limpia():
    try:
        raise ValueError("fallo con token=zzz999")
    except ValueError:
        import sys
        registro = logging.LogRecord("t", logging.ERROR, __file__, 1, "x", (), sys.exc_info())
    assert "zzz999" not in JsonFormatter().format(registro)


def test_extra_no_pisa_campos_base():
    set_correlation_id("real")
    d = _linea("m", correlation_id="falso", service="otro")
    assert d["correlation_id"] == "real" and d["service"] == "rides"
    assert d["extra_correlation_id"] == "falso"


def test_objeto_raro_no_revienta_ni_filtra():
    class Raro:
        def __str__(self):
            return "password=SECRETO"
    d = _linea("m", cosa=Raro())
    assert "SECRETO" not in json.dumps(d)


def test_redact_con_ciclo_no_revienta():
    a = {}
    a["a"] = a
    redact(a)
