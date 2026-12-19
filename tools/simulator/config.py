from dataclasses import dataclass, field
import math

# ---------------------------------------------------------------- perfiles
def hourly_profile(peaks: list[tuple[float, float, float]],
                   base: float = 0.15) -> tuple[float, ...]:
    """Multiplicador de demanda para las 24 horas, con media 1.0.
    peaks: lista de (hora_del_pico, altura, anchura_en_horas).
    base:  nivel mínimo (la madrugada nunca es cero).
    """
    raw = []
    for h in range(24):
        v = base
        for centre, height, width in peaks:
            # distancia circular, para que un pico a las 23h afecte a las 0h
            d = min(abs(h - centre), 24 - abs(h - centre))
            v += height * math.exp(-(d ** 2) / (2 * width ** 2))
        raw.append(v)
    mean = sum(raw) / 24
    return tuple(round(v / mean, 3) for v in raw)


COMMUTER = hourly_profile([(8, 1.0, 1.2), (18, 1.0, 1.5)])
UNIVERSITY = hourly_profile([(8, 1.0, 1.0), (14, 0.9, 1.2), (20, 0.4, 1.5)])
LEISURE = hourly_profile([(13, 0.6, 1.5), (19, 1.0, 2.0)])
PORT = hourly_profile([(12, 1.0, 2.5), (17, 0.5, 2.0)])
RESIDENTIAL = hourly_profile([(8, 0.8, 1.0), (19, 0.9, 1.5)])


# ------------------------------------------------------------------ zonas
@dataclass(frozen=True)
class ZoneConfig:
    zone_id: str                 # slug estable: acaba en los eventos y en el lake
    name: str
    profile: tuple[float, ...]   # 24 multiplicadores
    fleet: dict[str, int]        # vehicle_type -> nº de recursos iniciales
    popularity: float = 1.0      # peso como origen de viajes
    attraction: float = 1.0      # peso como destino de viajes


ZONES: tuple[ZoneConfig, ...] = (
    ZoneConfig("triana",       "Triana",              COMMUTER,    {"bike": 14, "scooter": 16}, 1.4, 1.3),
    ZoneConfig("vegueta",      "Vegueta",             LEISURE,     {"bike": 10, "scooter": 12}, 1.0, 1.2),
    ZoneConfig("las-canteras", "Las Canteras",        LEISURE,     {"bike": 16, "scooter": 14}, 1.3, 1.5),
    ZoneConfig("santa-catalina", "Puerto / Sta. Catalina", PORT,   {"bike": 10, "scooter": 10}, 1.0, 1.0),
    ZoneConfig("universidad",  "Campus Universitario", UNIVERSITY, {"bike": 12, "scooter": 18}, 1.5, 1.4),
    ZoneConfig("mesa-y-lopez", "Mesa y López",        COMMUTER,    {"bike": 8,  "scooter": 12}, 1.2, 1.1),
    ZoneConfig("guanarteme",   "Guanarteme",          RESIDENTIAL, {"bike": 8,  "scooter": 8},  0.8, 0.8),
    ZoneConfig("schamann",     "Schamann",            RESIDENTIAL, {"bike": 6,  "scooter": 8},  0.7, 0.6),
)

ZONE_BY_ID = {z.zone_id: z for z in ZONES}
VEHICLE_TYPES = ("bike", "scooter")


# --------------------------------------------------------------- umbrales
# En la plataforma real son variables de entorno; aquí, valores por defecto.
LOW_BATTERY_PCT = 20            # <= 20 % -> VehicleBatteryLow
USAGE_THRESHOLD = 40            # usos desde la última revisión -> VehicleUsageThresholdReached
RESERVATION_TTL_SECONDS = 60    # TTL de demo (L1)

# Regla de L5 (§6 del plan): hotspot si disponibles < 3 y demanda_1h > 10
HOTSPOT_MAX_AVAILABLE = 3
HOTSPOT_MIN_DEMAND_1H = 10


# ------------------------------------------------------ parámetros de simulación
@dataclass
class SimParams:
    users: int = 1500
    # búsquedas por hora y zona en una hora de multiplicador 1.0 y popularidad 1.0
    searches_per_hour_per_zone: float = 25.0
    p_reserve_after_search: float = 0.45
    p_confirm: float = 0.85           # si no confirma -> expira
    p_cancel: float = 0.08            # cancela tras confirmar
    p_ride_without_reservation: float = 0.30   # fracción de viajes directos (§3.1)
    ride_minutes: tuple[int, int] = (6, 35)    # rango de duración
    battery_drain_per_minute: float = 0.6      # % por minuto de viaje
    telemetry_interval_minutes: int = 5
    price_per_minute: float = 0.25             # facturación simulada
    # --hotspot
    hotspot_extra_demand: float = 6.0          # multiplicador de búsquedas en la zona forzada
    hotspot_initial_available: int = 2         # recursos que se dejan disponibles


@dataclass
class SimConfig:
    zones: tuple[ZoneConfig, ...] = ZONES
    params: SimParams = field(default_factory=SimParams)