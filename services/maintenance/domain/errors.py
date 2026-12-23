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
    """El vehículo ya tiene una orden abierta. Repetir la petición no sirve."""
    code = "order_already_open"

    def __init__(self, order_id: str) -> None:
        super().__init__("el vehículo ya tiene una orden de mantenimiento abierta")
        self.order_id = order_id


class InvalidTransition(MaintenanceError):
    """La orden no está en el estado que necesita la acción (plan §4). Repetirla no sirve."""
    code = "invalid_order_status"

    def __init__(self, actual: str, necesario: str) -> None:
        super().__init__(f"la orden está en {actual} y esta acción necesita {necesario}")


class ConcurrentUpdate(MaintenanceError):
    """Otra petición cambió los datos a la vez. No se ha aplicado nada: se puede repetir."""
    code = "concurrent_update"


class Forbidden(MaintenanceError):
    code = "forbidden"
