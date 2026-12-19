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


class OrderNotEditable(MaintenanceError):
    """El trabajo de la orden ya terminó: no admite más tareas."""
    code = "order_not_editable"


class ConcurrentUpdate(MaintenanceError):
    """Otra petición cambió los datos a la vez. No se ha aplicado nada: se puede repetir."""
    code = "concurrent_update"


class Forbidden(MaintenanceError):
    code = "forbidden"
