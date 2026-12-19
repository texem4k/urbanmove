"""Factory: asocia métodos de ports.py -> implementación.

Los imports de boto3 son perezosos: los tests con backend memory no lo necesitan.
Las credenciales las resuelve boto3 (rol en Lambda/Fargate, `aws_profile` en local);
nunca pasan por el código ni por los logs.
"""
from __future__ import annotations

from urbanmove_shared.config import ConfigError, Settings, env_str
from urbanmove_shared.ports import (Clock, EventConsumer, EventPublisher, MetricsSink,
                                    ObjectStore, SecretStore)

# Reintentos: con AWS los hace boto3 (ver `_boto_client`); en memoria no hay fallos pasajeros.

_MEMORY_BUS = None
_MEMORY_STORE = None
_MEMORY_METRICS = None
_MEMORY_SECRETS = None


def _memory_bus():
    global _MEMORY_BUS
    if _MEMORY_BUS is None:
        from .memory.sqs_consumer import InMemoryBus
        _MEMORY_BUS = InMemoryBus()
    return _MEMORY_BUS


def reset_memory_bus() -> None:
    """Para tests: empieza con un bus y un object store vacíos."""
    global _MEMORY_BUS, _MEMORY_STORE, _MEMORY_METRICS, _MEMORY_SECRETS
    _MEMORY_BUS = None
    _MEMORY_STORE = None
    _MEMORY_METRICS = None
    _MEMORY_SECRETS = None


def _boto_client(settings: Settings, servicio: str):
    """Único sitio donde se crean clientes boto3 (S3, SQS, DynamoDB...).

    Cubre el requisito del plan de "reintentos con backoff": el modo `standard` de botocore
    reintenta errores transitorios y throttling con backoff exponencial y jitter (en botocore,
    `max_attempts` cuenta los reintentos, sin el 1.er intento). Los fallos de
    procesamiento de mensajes SQS no se reintentan aquí: los cubren el visibility timeout + la DLQ.
    """
    import boto3
    from botocore.config import Config
    session = boto3.Session(profile_name=settings.aws_profile, region_name=settings.aws_region)
    config = Config(retries={"mode": "standard", "max_attempts": settings.aws_max_retries})
    return session.client(servicio, config=config)


def build_consumer(settings: Settings, queue: str) -> EventConsumer:
    if settings.backend == "memory":
        return _memory_bus()

    #Se requiere los adapters SQS finales de AWS

    #from .aws.sqs_consumer import SqsConsumer
    #sqs = _boto_client(settings, "sqs")
    #url = sqs.get_queue_url(QueueName=f"{settings.resource_prefix}{queue}")["QueueUrl"]
    #return SqsConsumer(sqs, url)


def build_publisher(settings: Settings) -> EventPublisher:
    if settings.backend == "memory":
        return _memory_bus()
    # Los ARN los inyecta Terraform: SNS_TOPIC_ARN_DOMAIN, SNS_TOPIC_ARN_INTERACTIONS, SNS_TOPIC_ARN_PLATFORM
    import os
    from .aws.sns_publisher import SnsPublisher
    from urbanmove_shared.outbox import TOPICOS
    arns = {t: env_str(os.environ, f"SNS_TOPIC_ARN_{t.upper()}") for t in TOPICOS}
    return SnsPublisher(_boto_client(settings, "sns"), arns)


def build_object_store(settings: Settings) -> ObjectStore:
    if settings.backend == "memory":
        global _MEMORY_STORE
        if _MEMORY_STORE is None:
            from .memory.s3_store import InMemoryObjectStore
            _MEMORY_STORE = InMemoryObjectStore()
        return _MEMORY_STORE
    if not settings.data_bucket:
        raise ConfigError("Falta la variable de entorno obligatoria DATA_BUCKET")

    #Se requiere los adapters S3 finales de AWS

    #from .aws.s3_store import S3Store
    #return S3Store(_boto_client(settings, "s3"), settings.data_bucket)


def build_clock(settings: Settings) -> Clock:
    """El reloj real vale para ambos backends; los tests crean un `FixedClock` directamente."""
    from .memory.clock import SystemClock
    return SystemClock()


def build_metrics_sink(settings: Settings) -> MetricsSink:
    if settings.backend == "memory":
        global _MEMORY_METRICS
        if _MEMORY_METRICS is None:
            from .memory.metrics import InMemoryMetricsSink
            _MEMORY_METRICS = InMemoryMetricsSink()
        return _MEMORY_METRICS
    from .aws.emf_metrics import EmfMetricsSink
    return EmfMetricsSink(
        settings.metrics_namespace,
        default_dimensions={"service": settings.service_name, "environment": settings.environment},
    )


def build_secret_store(settings: Settings) -> SecretStore:
    if settings.backend == "memory":
        global _MEMORY_SECRETS
        if _MEMORY_SECRETS is None:
            from .memory.secrets import InMemorySecretStore
            _MEMORY_SECRETS = InMemorySecretStore()
        return _MEMORY_SECRETS
    raise NotImplementedError("secret store AWS (SSM) pendiente de implementar")
