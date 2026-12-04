"""Factory: asocia métodos de ports.py -> implementación.

Los imports de boto3 son perezosos: los tests con backend memory no lo necesitan.
Las credenciales las resuelve boto3 (rol en Lambda/Fargate, `aws_profile` en local);
nunca pasan por el código ni por los logs.
"""
from __future__ import annotations

from urbanmove_shared.config import ConfigError, Settings
from urbanmove_shared.ports import EventConsumer, EventPublisher, ObjectStore

_MEMORY_BUS = None
_MEMORY_STORE = None


def _memory_bus():
    global _MEMORY_BUS
    if _MEMORY_BUS is None:
        from .memory.sqs_consumer import InMemoryBus
        _MEMORY_BUS = InMemoryBus()
    return _MEMORY_BUS


def reset_memory_bus() -> None:
    """Para tests: empieza con un bus y un object store vacíos."""
    global _MEMORY_BUS, _MEMORY_STORE
    _MEMORY_BUS = None
    _MEMORY_STORE = None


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
