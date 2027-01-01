"""Tests de config.py. Pasan un dict como entorno: no tocan el entorno real ni AWS."""
import pytest
from urbanmove_shared.adapters.factory import _boto_client
from urbanmove_shared.config import ConfigError, Settings, env_bool, env_int, env_str


def test_verifica_backoff_retry(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    settings = Settings.from_env({"AWS_MAX_RETRIES": "3"})
    client = _boto_client(settings, "sqs")
    retries = client.meta.config.retries
    assert retries["mode"] == "standard"
    assert retries["total_max_attempts"] == 4  # 3 reintentos + el primer intento


def test_valores_por_defecto():
    s = Settings.from_env({})
    assert s.environment == "local"
    assert s.aws_region == "us-east-1"
    assert s.log_level == "INFO"
    assert s.aws_profile is None


def test_leer_environment_y_normaliza():
    s = Settings.from_env({"SERVICE_NAME": "rides", "LOG_LEVEL": "debug", "AWS_PROFILE": ""})
    assert s.service_name == "rides"
    assert s.log_level == "DEBUG"   # se pasa a mayúsculas
    assert s.aws_profile is None    # cadena vacía = sin perfil


def test_niveles_log_invalidos():
    with pytest.raises(ConfigError):
        Settings.from_env({"LOG_LEVEL": "CHARLATAN"})


def test_valor_requerido():
    with pytest.raises(ConfigError):
        env_str({}, "TABLE_NAME")


def test_env_int_y_bool():
    assert env_int({"N": "5"}, "N") == 5
    assert env_int({}, "N", 3) == 3
    with pytest.raises(ConfigError):
        env_int({"N": "abc"}, "N")
    assert env_bool({"X": "Sí"}, "X") is True
    assert env_bool({}, "X") is False
    with pytest.raises(ConfigError):
        env_bool({"X": "quizá"}, "X")


def test_settings_es_inmutable():
    s = Settings.from_env({})
    with pytest.raises(Exception):
        s.log_level = "DEBUG"


def test_empty_bool_valor_por_defecto():
    assert env_bool({"X": ""}, "X", True) is True
    assert env_bool({"X": "no"}, "X", True) is False


def test_perfil_vacío():
    assert Settings.from_env({"AWS_PROFILE": "   "}).aws_profile is None


def test_no_repetir_valor():
    for f, valor in ((env_int, "clave-secreta-123"), (env_bool, "clave-secreta-123")):
        with pytest.raises(ConfigError) as e:
            f({"X": valor}, "X")
        assert "clave-secreta-123" not in str(e.value)
    with pytest.raises(ConfigError) as e:
        Settings.from_env({"LOG_LEVEL": "clave-secreta-123"})
    assert "clave-secreta-123" not in str(e.value)


def test_aws_max_retries():
    assert Settings.from_env({}).aws_max_retries == 4
    assert Settings.from_env({"AWS_MAX_RETRIES": "0"}).aws_max_retries == 0
    with pytest.raises(ConfigError):
        Settings.from_env({"AWS_MAX_RETRIES": "-1"})


def test_env_secret():
    from urbanmove_shared.config import SECRETOS_DE_EJEMPLO, env_secret
    bueno, ejemplo = "s" * 32, sorted(SECRETOS_DE_EJEMPLO)[0]
    assert env_secret({"K": f" {bueno} "}, "K", "aws") == bueno
    assert env_secret({}, "K", "memory") is None
    assert env_secret({"K": ejemplo}, "K", "memory") == ejemplo  # en local sí vale
    for env, backend, obligatorio in (({}, "aws", False), ({}, "memory", True), ({"K": "corta"}, "memory", False),
                                      ({"K": ejemplo}, "aws", False)):
        with pytest.raises(ConfigError) as error:
            env_secret(env, "K", backend, obligatorio)
        assert "corta" not in str(error.value) and ejemplo not in str(error.value)


def test_todos_los_secretos_de_env_example_se_rechazan_en_aws():
    """Una clave nueva en .env.example que no se añada a SECRETOS_DE_EJEMPLO se aceptaría en AWS."""
    from pathlib import Path

    from urbanmove_shared.config import SECRETOS_DE_EJEMPLO
    lineas = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8").splitlines()
    claves = {valor for nombre, _, valor in (linea.partition("=") for linea in lineas)
              if nombre.endswith("_KEY") and valor}
    assert claves and claves <= SECRETOS_DE_EJEMPLO
