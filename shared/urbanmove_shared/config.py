"""Configuración por variables de entorno.

Idea: ningún módulo lee `os.environ` por su cuenta. Todo pasa por aquí, así
hay un único sitio donde ver qué configuración existe y los tests
pueden pasar un diccionario falso en vez de tocar el entorno real.
Solo biblioteca estándar.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

NIVELES_LOG = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
BACKENDS = ("memory", "aws")
_VERDADERO = {"1", "true", "yes", "si", "sí", "on"}
_FALSO = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """La configuración falta o es inválida. Fallar al arrancar es mejor que fallar a mitad de un viaje."""


# --- Lectores genéricos: los reutilizarán los servicios para sus propias variables ---

def env_str(env: Mapping[str, str], nombre: str, defecto: str | None = None) -> str:
    """Lee una variable de texto. Si falta y no hay valor por defecto, error claro."""
    valor = env.get(nombre)
    if valor is None or valor.strip() == "":
        if defecto is None:
            raise ConfigError(f"Falta la variable de entorno obligatoria {nombre}")
        return defecto
    return valor.strip()


def env_int(env: Mapping[str, str], nombre: str, defecto: int | None = None) -> int:
    texto = env_str(env, nombre, None if defecto is None else str(defecto))
    try:
        return int(texto)
    except ValueError:
        # Nunca se repite el valor en el mensaje: podría ser un secreto mal configurado.
        raise ConfigError(f"{nombre} debe ser un entero") from None


def env_bool(env: Mapping[str, str], nombre: str, defecto: bool = False) -> bool:
    texto = (env.get(nombre) or "").strip().lower()
    if texto == "":  # variable ausente o vacía = sin definir -> valor por defecto
        return defecto
    if texto in _VERDADERO:
        return True
    if texto in _FALSO:
        return False
    raise ConfigError(f"{nombre} debe ser booleano (true/false)")


# Valores públicos de `.env.example`: sirven en local, pero nunca en AWS.
SECRETOS_DE_EJEMPLO = frozenset({
    "clave-solo-para-desarrollo-local-no-usar-en-aws",
    "seudonimos-solo-para-desarrollo-local-no-usar-en-aws",
    "token-de-servicio-solo-para-desarrollo-local-no-usar-en-aws",
    "expiracion-solo-para-desarrollo-local-no-usar-en-aws",
    "detector-solo-para-desarrollo-local-no-usar-en-aws",
})
LONGITUD_MINIMA_SECRETO = 32  # bytes


def env_secret(env: Mapping[str, str], nombre: str, backend: str, obligatorio: bool = False) -> str | None:
    """Lee un secreto (en AWS, ECS lo inyecta desde SSM como variable de entorno).

    Con `backend` "aws" es obligatorio y no puede ser uno de `.env.example`. En memoria solo lo es
    si `obligatorio`; si falta, devuelve None y quien llama decide (p. ej. generar uno aleatorio).
    El valor nunca aparece en los errores.
    """
    valor = (env.get(nombre) or "").strip()
    if not valor:
        if backend == "aws" or obligatorio:
            raise ConfigError(f"Falta la variable de entorno obligatoria {nombre}")
        return None
    if len(valor.encode()) < LONGITUD_MINIMA_SECRETO:
        raise ConfigError(f"{nombre} debe tener al menos {LONGITUD_MINIMA_SECRETO} bytes")
    if backend == "aws" and valor in SECRETOS_DE_EJEMPLO:
        raise ConfigError(f"{nombre} es el valor público de .env.example: genera uno propio para AWS")
    return valor


# --- Configuración común a todos los servicios y Lambdas ---

@dataclass(frozen=True)  # frozen: nadie la modifica por accidente después de crearla
class Settings:
    service_name: str
    environment: str          # local | dev | prod
    aws_region: str
    aws_profile: str | None   # None en Lambda/Fargate (usan el rol);
    log_level: str
    resource_prefix: str      # p. ej. "um-texe-": evita choques entre las 4 cuentas
    backend: str = "memory"   # memory | aws (memory: tests y desarrollo sin AWS)
    data_bucket: str | None = None  # bucket S3 del datalake (solo backend aws)
    metrics_namespace: str = "UrbanMove"  # namespace de CloudWatch para las métricas EMF
    aws_max_retries: int = 4  # reintentos (además del 1.er intento) de los clientes boto3

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        nivel = env_str(env, "LOG_LEVEL", "INFO").upper()
        if nivel not in NIVELES_LOG:
            raise ConfigError(f"LOG_LEVEL debe ser uno de {NIVELES_LOG}")
        backend = env_str(env, "BACKEND", "memory").lower()
        if backend not in BACKENDS:
            raise ConfigError(f"BACKEND debe ser uno de {BACKENDS}")
        max_retries = env_int(env, "AWS_MAX_RETRIES", 4)
        if max_retries < 0:
            raise ConfigError("AWS_MAX_RETRIES debe ser >= 0")
        return cls(
            service_name=env_str(env, "SERVICE_NAME", "unknown"),
            environment=env_str(env, "ENVIRONMENT", "local"),
            aws_region=env_str(env, "AWS_REGION", "us-east-1"),
            aws_profile=(env.get("AWS_PROFILE") or "").strip() or None,  # "" en .env.example -> None
            log_level=nivel,
            resource_prefix=env_str(env, "RESOURCE_PREFIX", "um-"),
            backend=backend,
            data_bucket=(env.get("DATA_BUCKET") or "").strip() or None,
            metrics_namespace=env_str(env, "METRICS_NAMESPACE", "UrbanMove"),
            aws_max_retries=max_retries,
        )
