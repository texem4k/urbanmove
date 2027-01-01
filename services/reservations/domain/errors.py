"""Errores de negocio de Reservas.

`code` es parte del contrato de la API: los clientes deciden con él, no con el texto.
"""
from __future__ import annotations


class ReservationError(Exception):
    """Base de los errores esperables."""
    code = "reservation_error"


class Forbidden(ReservationError):
    code = "forbidden"


class ReservationNotFound(ReservationError):
    """No existe, o es de otro usuario: no se distingue, para no revelar que existe."""
    code = "reservation_not_found"


class VehicleNotFound(ReservationError):
    code = "vehicle_not_found"


class VehicleNotAvailable(ReservationError):
    """El vehículo no está disponible o ya lo ha reservado alguien."""
    code = "vehicle_not_available"


class ReservationNotActive(ReservationError):
    """La reserva ya terminó (completada, cancelada o caducada), o no está en el estado que pide la acción."""
    code = "reservation_not_active"


class ReservationExpired(ReservationError):
    """Pasó su plazo. Aún puede constar como activa hasta que L1 (o una reserva nueva del vehículo) la caduque."""
    code = "reservation_expired"


class ConcurrentUpdate(ReservationError):
    """Otra petición cambió la reserva a la vez. No se aplicó nada: se puede repetir."""
    code = "concurrent_update"


class AvailabilityUnavailable(ReservationError):
    """Disponibilidad no responde. No se reservó nada: se puede repetir más tarde."""
    code = "availability_unavailable"
    retry_after = 5  # segundos
