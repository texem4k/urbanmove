"""Tests de config.py. Pasan un dict como entorno: no tocan el entorno real ni AWS."""
import pytest

from urbanmove_shared.config import ConfigError, Settings, env_bool, env_int, env_str


def test_valores_por_defecto():
    s = Settings.from_env({})
    assert s.environment == "local"
    assert s.aws_region == "us-east-1"
    assert s.log_level == "INFO"
    assert s.aws_profile is None


def test_lee_el_entorno_y_normaliza():
    s = Settings.from_env({"SERVICE_NAME": "rides", "LOG_LEVEL": "debug", "AWS_PROFILE": ""})
    assert s.service_name == "rides"
    assert s.log_level == "DEBUG"   # se pasa a mayúsculas
    assert s.aws_profile is None    # cadena vacía = sin perfil


def test_nivel_de_log_invalido():
    with pytest.raises(ConfigError):
        Settings.from_env({"LOG_LEVEL": "CHARLATAN"})


def test_obligatoria_sin_valor():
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


def test_bool_vacio_usa_el_valor_por_defecto():
    assert env_bool({"X": ""}, "X", True) is True
    assert env_bool({"X": "no"}, "X", True) is False


def test_perfil_solo_espacios_es_none():
    assert Settings.from_env({"AWS_PROFILE": "   "}).aws_profile is None


def test_los_errores_no_repiten_el_valor():
    for f, valor in ((env_int, "clave-secreta-123"), (env_bool, "clave-secreta-123")):
        with pytest.raises(ConfigError) as e:
            f({"X": valor}, "X")
        assert "clave-secreta-123" not in str(e.value)
    with pytest.raises(ConfigError) as e:
        Settings.from_env({"LOG_LEVEL": "clave-secreta-123"})
    assert "clave-secreta-123" not in str(e.value)
