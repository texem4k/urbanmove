"""MetricsSink en memoria: guarda cada `emit` para hacer asserts en los tests."""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Metric:
    name: str
    value: float
    unit: str = "Count"
    dimensions: dict[str, str] = field(default_factory=dict)


class InMemoryMetricsSink:
    def __init__(self) -> None:
        self.metrics: list[Metric] = []

    def emit(self, name: str, value: float, unit: str = "Count",
             dimensions: dict[str, str] | None = None) -> None:
        if not name:
            raise ValueError("La métrica necesita nombre")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("El valor de la métrica debe ser un número finito")
        self.metrics.append(Metric(name, float(value), unit, dict(dimensions or {})))

    def values(self, name: str) -> list[float]:
        return [m.value for m in self.metrics if m.name == name]


class NullMetricsSink:
    """No hace nada: para código que no necesita métricas."""

    def emit(self, name: str, value: float, unit: str = "Count",
             dimensions: dict[str, str] | None = None) -> None:
        return None
