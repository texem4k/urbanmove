"""Factory: asocia métodos de ports.py -> implementación.

Los imports de boto3 son perezosos: los tests con backend memory no lo necesitan.
Las credenciales las resuelve boto3 (rol en Lambda/Fargate, `aws_profile` en local);
nunca pasan por el código ni por los logs.
"""
from __future__ import annotations

from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.ports import (Clock, EventConsumer, EventPublisher, MetricsSink,
                                    ObjectStore, SecretStore)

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
    import boto3
    session = boto3.Session(profile_name=settings.aws_profile, region_name=settings.aws_region)
    return session.client(servicio)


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
    # TODO: no hay adaptador SNS todavía (publicar a los topics del plan §5).
    raise NotImplementedError("publisher AWS (SNS) pendiente de implementar")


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
    raise NotImplementedError("sink de métricas AWS (EMF) pendiente de implementar")


def build_secret_store(settings: Settings) -> SecretStore:
    if settings.backend == "memory":
        global _MEMORY_SECRETS
        if _MEMORY_SECRETS is None:
            from .memory.secrets import InMemorySecretStore
            _MEMORY_SECRETS = InMemorySecretStore()
        return _MEMORY_SECRETS
    raise NotImplementedError("secret store AWS (SSM) pendiente de implementar")
