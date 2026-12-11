from dataclasses import dataclass, field
from uuid import UUID, uuid4


class InvalidZone(ValueError):
    """Los datos de la zona incumplen una invariante del dominio."""


class ZoneNotFound(LookupError):
    """No existe ninguna zona con ese id."""


class ZoneInactive(Exception):
    """La zona está dada de baja (borrado lógico) y no admite cambios."""


@dataclass(frozen=True)
class Zone:
    name: str
    capacity: int
    active: bool
    id: UUID = field(default_factory=uuid4)
    # TODO restricciones de aparcamiento: objeto de valor inmutable (ParkingRestrictions)
    #   con los tipos de vehículo permitidos (frozenset de un enum BIKE/SCOOTER).
    #   Pendiente decidir si la capacidad es un total por zona o una por tipo de vehículo;
    #   si es por tipo, `capacity` pasaría a vivir dentro de las restricciones.
    # TODO área de operación: objeto de valor inmutable (OperatingArea), en principio un
    #   círculo (latitud, longitud, radio en metros). Validar rangos: lat [-90, 90],
    #   lon [-180, 180], radio > 0.

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise InvalidZone("el id debe ser un UUID")
        if not isinstance(self.name, str) or not self.name.strip():
            raise InvalidZone("el nombre no puede estar vacío")
        if not isinstance(self.capacity, int) or isinstance(self.capacity, bool):
            raise InvalidZone("la capacidad debe ser un entero")
        if self.capacity < 0:
            raise InvalidZone("la capacidad no puede ser negativa")
        if not isinstance(self.active, bool):
            raise InvalidZone("active debe ser un booleano")
