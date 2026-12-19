import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from uuid import UUID, uuid4


class InvalidZone(ValueError):
    """Los datos de la zona incumplen una invariante del dominio."""


class ZoneNotFound(LookupError):
    """No existe ninguna zona con ese id."""


class ZoneInactive(Exception):
    """La zona está dada de baja (borrado lógico) y no admite cambios."""


class CapacityBelowOccupancy(Exception):
    """La capacidad nueva deja la zona por encima de sus límites con lo que ya hay aparcado."""


class VehicleType(str, Enum):
    BIKE = "BIKE"
    SCOOTER = "SCOOTER"


def _is_number(valor) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)


@dataclass(frozen=True)
class OperatingArea:
    """Círculo donde opera la zona: centro (x = longitud, y = latitud, en grados) y radio en metros.

    No se puede cambiar: para mover el área hay que dar de baja la zona y crear otra.
    """

    x: float
    y: float
    radius_m: float

    def __post_init__(self) -> None:
        for nombre in ("x", "y", "radius_m"):
            valor = getattr(self, nombre)
            if not _is_number(valor):
                raise InvalidZone(f"{nombre} debe ser un número finito")
            object.__setattr__(self, nombre, float(valor))  # 28 y 28.0 son la misma área
        if not -180 <= self.x <= 180:
            raise InvalidZone("x (longitud) debe estar entre -180 y 180")
        if not -90 <= self.y <= 90:
            raise InvalidZone("y (latitud) debe estar entre -90 y 90")
        if self.radius_m <= 0:
            raise InvalidZone("el radio debe ser mayor que 0")


@dataclass(frozen=True)
class ParkingRestrictions:
    """Se admiten bicis y patinetes, pero ningún tipo puede ocupar más del 60 % de la capacidad.

    El límite por tipo se redondea hacia arriba: con capacidad 1 cabe 1, con 5 caben 3.
    Zonas no sabe qué hay aparcado: quien aparca (Viajes) o cambia la capacidad consulta la
    ocupación a Disponibilidad y la comprueba con `violations`.
    """

    capacity: int

    # 3/5 = 60 %. Entero para que el redondeo no dependa de la coma flotante.
    MAX_SHARE_NUM = 3
    MAX_SHARE_DEN = 5

    @property
    def max_per_vehicle_type(self) -> int:
        return -(-self.capacity * self.MAX_SHARE_NUM // self.MAX_SHARE_DEN)  # techo entero

    def violations(self, parked: Mapping[VehicleType, int]) -> list[str]:
        """Motivos por los que esa ocupación no cabe en la zona. Lista vacía si cabe."""
        motivos = []
        total = sum(parked.values())
        if total > self.capacity:
            motivos.append(f"hay {total} vehículos aparcados y la capacidad sería {self.capacity}")
        limite = self.max_per_vehicle_type
        for tipo in VehicleType:
            cantidad = parked.get(tipo, 0)
            if cantidad > limite:
                motivos.append(f"hay {cantidad} {tipo.value} y el máximo por tipo sería {limite}")
        return motivos


@dataclass(frozen=True)
class Zone:
    name: str
    capacity: int
    active: bool
    operating_area: OperatingArea
    id: UUID = field(default_factory=uuid4)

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
        if not isinstance(self.operating_area, OperatingArea):
            raise InvalidZone("operating_area debe ser un OperatingArea")

    @property
    def parking_restrictions(self) -> ParkingRestrictions:
        return ParkingRestrictions(self.capacity)
