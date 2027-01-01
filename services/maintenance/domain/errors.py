"""Errores de negocio de Mantenimiento.

`code` es parte del contrato de la API: los clientes deciden con él, no con el texto.
"""
from __future__ import annotations


class MaintenanceError(Exception):
    """Base de los errores esperables."""
    code = "maintenance_error"


class OrderNotFound(MaintenanceError):
    code = "order_not_found"


class OrderAlreadyOpen(MaintenanceError):
    """El vehículo ya tiene una orden abierta. A la API solo llega si lo que se pide ya está en ella: repetir la
    petición no sirve."""
    code = "order_already_open"

    def __init__(self, order_id: str) -> None:
        super().__init__("el vehículo ya tiene una orden abierta o pendiente por ese motivo")
        self.order_id = order_id


class InvalidTransition(MaintenanceError):
    """La orden no está en el estado que necesita la acción (plan §4). Repetirla no sirve."""
    code = "invalid_order_status"

    def __init__(self, actual: str, necesario: str) -> None:
        super().__init__(f"la orden está en {actual} y esta acción necesita {necesario}")


class VehicleNotFound(MaintenanceError):
    """Disponibilidad no conoce el vehículo."""
    code = "vehicle_not_found"


class VehicleNotWithdrawable(MaintenanceError):
    """El vehículo no está en un estado desde el que se pueda retirar (plan §4), p. ej. está en uso."""
    code = "vehicle_not_withdrawable"


class AvailabilityUnavailable(MaintenanceError):
    """No se pudo saber el estado del vehículo. No se ha aplicado nada: se puede repetir más tarde."""
    code = "availability_unavailable"


class TaskChanged(MaintenanceError):
    """La tarea que se ha verificado no es la de la orden."""
    code = "task_changed"


class RepairNotAllowed(MaintenanceError):
    """Solo se pasa a una reparación si la tarea no lo es ya y la verificación ha fallado."""
    code = "repair_not_allowed"


class ConcurrentUpdate(MaintenanceError):
    """Otra petición cambió los datos a la vez. No se ha aplicado nada: se puede repetir."""
    code = "concurrent_update"


class Forbidden(MaintenanceError):
    code = "forbidden"
