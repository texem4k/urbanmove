"""Lógica de la Lambda `maintenance-detector` (L2, plan §6): avisos de SQS -> órdenes de mantenimiento.

`detect` recibe los mensajes ya leídos por AWS y las dependencias; no conoce boto3 ni HTTP.
Configurar el event source mapping con `ReportBatchItemFailures`: solo vuelven a la cola los mensajes
que fallan, y los que nunca podrán procesarse acaban en la DLQ.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Any, Protocol

from urbanmove_shared.adapters.aws.sqs_consumer import read_sqs_body
from urbanmove_shared.adapters.memory.processed_events import process_once
from urbanmove_shared.envelope import Envelope
from urbanmove_shared.logging import get_logger, set_correlation_id
from urbanmove_shared.ports import MetricsSink, ProcessedEvents

log = get_logger("maintenance_detector")

# Los motivos de orden de Mantenimiento, del más urgente al menos.
PRIORIDAD = ("BREAKDOWN", "LOW_BATTERY", "REVIEW_DUE")
MOTIVOS = {"VehicleBatteryLow": "LOW_BATTERY", "VehicleUsageThresholdReached": "REVIEW_DUE"}
INCIDENCIA = "IncidentReported"
INCIDENCIAS_CON_ORDEN = frozenset({"BREAKDOWN", "VANDALISM", "BLOCKED"})
DESAPARECIDO = "MISSING"  # no hay vehículo que reparar: solo se deja constancia


@dataclass(frozen=True)
class Aviso:
    """Un problema de un vehículo, con los datos que pide Mantenimiento."""
    vehicle_id: str
    vehicle_type: str
    zone_id: str
    reason: str
    detected_at: str
    description: str | None = None


class AlreadyRequested(Exception):
    """El vehículo ya tiene una orden abierta o pendiente por ese motivo: el aviso está atendido."""


class MaintenanceUnavailable(Exception):
    """Mantenimiento no responde o no acepta a L2: con los demás avisos pasaría lo mismo."""


class Maintenance(Protocol):
    def open_order(self, aviso: Aviso) -> bool:
        """True si abre una orden. False si el vehículo ya tiene una: Mantenimiento atenderá el aviso al acabarla.
        Lanza AlreadyRequested si el aviso no aporta nada nuevo."""
        ...


def read_aviso(event: Envelope) -> Aviso | None:
    """None si el evento no pide ninguna orden. Lanza ValueError si le faltan datos."""
    descripcion = None
    if event.event_type == INCIDENCIA:
        tipo = _texto(event, "incident_type")
        if tipo == DESAPARECIDO:
            return None
        if tipo not in INCIDENCIAS_CON_ORDEN:
            raise ValueError("'incident_type' desconocido")
        # Solo el tipo y el identificador: el texto de la incidencia lo escribe el usuario.
        motivo, descripcion = "BREAKDOWN", f"Incidencia {_texto(event, 'incident_id')} ({tipo})"
    elif event.event_type in MOTIVOS:
        motivo = MOTIVOS[event.event_type]
    else:
        return None
    return Aviso(_texto(event, "vehicle_id"), _texto(event, "vehicle_type"), _texto(event, "zone_id"), motivo,
                 event.timestamp, descripcion)


def _texto(event: Envelope, campo: str) -> str:
    valor = event.data.get(campo)
    if not isinstance(valor, str) or not valor:
        raise ValueError(f"'{campo}' falta o no es un texto")
    return valor


def detect(records: list[dict[str, Any]], processed: ProcessedEvents, maintenance: Maintenance,
           metrics: MetricsSink) -> dict[str, list[dict[str, str]]]:
    """Pide a Mantenimiento una orden por aviso.

    Atiende el lote por urgencia: si llegan a la vez una avería y una batería baja del mismo vehículo, la
    orden es la de la avería. Si Mantenimiento no responde, no insiste con el resto del lote.
    """
    fallos: list[str] = []
    pendientes: list[tuple[str, Envelope, Aviso]] = []
    cuenta = {"MaintenanceOrderOpened": 0, "MaintenanceNoticeRecorded": 0, "MissingVehicleReported": 0,
              "MaintenanceDetectionFailed": 0}
    for record in records:
        # Nunca se registra el contenido del mensaje: puede llevar datos personales.
        try:
            event = read_sqs_body(record["body"])
            aviso = read_aviso(event)
        except ValueError as exc:
            log.error("aviso no válido: %s", exc, extra={"message_id": record["messageId"]})
            fallos.append(record["messageId"])
            continue
        if aviso is not None:
            pendientes.append((record["messageId"], event, aviso))
        elif event.event_type == INCIDENCIA:
            cuenta["MissingVehicleReported"] += 1
            log.warning("vehículo desaparecido: no se abre orden",
                        extra={"event_id": event.event_id, "event_correlation_id": event.correlation_id})

    pendientes.sort(key=lambda pendiente: PRIORIDAD.index(pendiente[2].reason))
    for i, (message_id, event, aviso) in enumerate(pendientes):
        try:
            # En su propio contexto: el `correlation_id` de un aviso no pasa al siguiente.
            resultado = contextvars.copy_context().run(_atender, event, aviso, processed, maintenance)
        except MaintenanceUnavailable as exc:
            log.error("Mantenimiento no está disponible: %s", exc, extra={"pendientes": len(pendientes) - i})
            fallos += [pendiente[0] for pendiente in pendientes[i:]]
            break
        except Exception:  # noqa: BLE001 - un aviso que falla no detiene los demás
            log.exception("aviso no procesado", extra={"event_id": event.event_id, "event_type": event.event_type})
            fallos.append(message_id)
            continue
        if resultado:
            cuenta[resultado] += 1

    cuenta["MaintenanceDetectionFailed"] = len(fallos)
    for nombre, valor in cuenta.items():
        if valor:
            metrics.emit(nombre, valor)
    return {"batchItemFailures": [{"itemIdentifier": message_id} for message_id in fallos]}


def _atender(event: Envelope, aviso: Aviso, processed: ProcessedEvents, maintenance: Maintenance) -> str | None:
    """La métrica de lo que se ha hecho; None si el aviso ya se había atendido."""
    set_correlation_id(event.correlation_id)
    resultado = None

    def abrir(_: Envelope) -> None:
        nonlocal resultado
        try:
            resultado = "MaintenanceOrderOpened" if maintenance.open_order(aviso) else "MaintenanceNoticeRecorded"
        except AlreadyRequested:
            pass  # no es un fallo: reintentarlo acabaría llevándolo a la DLQ

    process_once(processed, event, abrir)
    log.info("aviso atendido", extra={"event_id": event.event_id, "vehicle_id": aviso.vehicle_id,
                                      "reason": aviso.reason, "resultado": resultado or "repetido"})
    return resultado
