"""Relojes: el real y uno controlable para tests (sin `sleep`)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    """Hora fija que solo cambia con `advance` o `set`."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = self._check(start or datetime(2026, 1, 1, tzinfo=timezone.utc))

    @staticmethod
    def _check(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("El reloj exige datetimes con zona horaria")
        return value.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        self._now = self._check(value)

    def advance(self, delta: timedelta) -> None:
        self._now += delta
