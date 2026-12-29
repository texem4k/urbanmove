"""MetricsSink para CloudWatch con Embedded Metric Format (EMF).

Cada `emit` escribe UNA línea JSON por stdout; CloudWatch Logs la convierte en una
métrica. No hay llamadas a la API ni credenciales: no añade latencia y no puede
fallar por throttling. Las métricas no se borran ni se editan una vez publicadas.

Cuidado con las dimensiones: cada combinación distinta de valores es una métrica
distinta (y se factura). Nunca uses ids de usuario, viaje o reserva como dimensión.
Solo biblioteca estándar.
"""
from __future__ import annotations

import json
import math
import re
import sys
from typing import TextIO

from urbanmove_shared.ports import Clock

# Unidades que admite CloudWatch
CLOUDWATCH_UNITS = frozenset({
    "Seconds", "Microseconds", "Milliseconds",
    "Bytes", "Kilobytes", "Megabytes", "Gigabytes", "Terabytes",
    "Bits", "Kilobits", "Megabits", "Gigabits", "Terabits",
    "Percent", "Count",
    "Bytes/Second", "Kilobytes/Second", "Megabytes/Second", "Gigabytes/Second", "Terabytes/Second",
    "Bits/Second", "Kilobits/Second", "Megabits/Second", "Gigabits/Second", "Terabits/Second",
    "Count/Second", "None",
})
MAX_DIMENSIONS = 30
_NAMESPACE_RE = re.compile(r"^[A-Za-z0-9._#:/-]{1,255}$")
_MAX_NAME = 1024
_RESERVED = {"_aws"}


class EmfMetricsSink:
    def __init__(
        self,
        namespace: str,
        clock: Clock | None = None,
        default_dimensions: dict[str, str] | None = None,
        stream: TextIO | None = None,
    ) -> None:
        if not _NAMESPACE_RE.match(namespace):
            raise ValueError("Namespace de CloudWatch inválido")
        if clock is None:
            from urbanmove_shared.adapters.memory.clock import SystemClock
            clock = SystemClock()
        self._namespace = namespace
        self._clock = clock
        self._defaults = dict(default_dimensions or {})
        self._stream = stream  # None = sys.stdout en el momento de escribir (compatible con capturas)
        self._check_dimensions(self._defaults)

    @staticmethod
    def _check_dimensions(dims: dict[str, str]) -> None:
        if len(dims) > MAX_DIMENSIONS:
            raise ValueError(f"CloudWatch admite como máximo {MAX_DIMENSIONS} dimensiones")
        for k, v in dims.items():
            if not isinstance(k, str) or not k or len(k) > _MAX_NAME or k in _RESERVED:
                raise ValueError("Nombre de dimensión inválido")
            if not isinstance(v, str) or not v or len(v) > _MAX_NAME:
                raise ValueError(f"Valor de la dimensión {k!r} inválido (texto no vacío)")

    def emit(self, name: str, value: float, unit: str = "Count",
             dimensions: dict[str, str] | None = None) -> None:
        if not isinstance(name, str) or not name or len(name) > _MAX_NAME or name in _RESERVED:
            raise ValueError("Nombre de métrica inválido")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("El valor de la métrica debe ser un número finito")
        if unit not in CLOUDWATCH_UNITS:
            raise ValueError(f"Unidad no admitida por CloudWatch: {unit!r}")
        dims = {**self._defaults, **(dimensions or {})}
        self._check_dimensions(dims)
        if name in dims:
            raise ValueError("Una dimensión no puede llamarse como la métrica")

        record = {
            "_aws": {
                "Timestamp": int(self._clock.now().timestamp() * 1000),
                "CloudWatchMetrics": [{
                    "Namespace": self._namespace,
                    "Dimensions": [sorted(dims)],
                    "Metrics": [{"Name": name, "Unit": unit}],
                }],
            },
            **dims,
            name: value,
        }
        out = self._stream if self._stream is not None else sys.stdout
        out.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        out.flush()
