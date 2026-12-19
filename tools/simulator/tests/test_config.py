import pytest

from tools.simulator.config import (
    ZONES, ZONE_BY_ID, VEHICLE_TYPES, SimConfig, SimParams,
    hourly_profile, COMMUTER, UNIVERSITY, LEISURE, PORT, RESIDENTIAL,
    HOTSPOT_MAX_AVAILABLE, HOTSPOT_MIN_DEMAND_1H,
)

PROFILES = {"COMMUTER": COMMUTER, "UNIVERSITY": UNIVERSITY,
            "LEISURE": LEISURE, "PORT": PORT, "RESIDENTIAL": RESIDENTIAL}


# ---------------------------------------------------------- hourly_profile
def test_hourly_profile_has_24_values():
    assert len(hourly_profile([(8, 1.0, 1.0)])) == 24


def test_hourly_profile_mean_is_one():
    p = hourly_profile([(8, 1.0, 1.2), (18, 1.0, 1.5)])
    assert sum(p) / 24 == pytest.approx(1.0, abs=0.01)


def test_hourly_profile_peaks_at_the_given_hour():
    p = hourly_profile([(8, 1.0, 1.0)])
    assert p.index(max(p)) == 8


def test_hourly_profile_never_zero_thanks_to_base():
    assert min(hourly_profile([(8, 1.0, 1.0)])) > 0


def test_hourly_profile_wraps_around_midnight():
    # un pico a las 23h debe subir también las 0h, más que las 12h
    p = hourly_profile([(23, 1.0, 1.0)])
    assert p[0] > p[12]


def test_hourly_profile_two_peaks():
    p = hourly_profile([(8, 1.0, 1.0), (18, 1.0, 1.0)])
    assert p[8] > p[13] and p[18] > p[13]


@pytest.mark.parametrize("name", PROFILES)
def test_named_profiles_are_valid(name):
    p = PROFILES[name]
    assert len(p) == 24
    assert sum(p) / 24 == pytest.approx(1.0, abs=0.01)
    assert all(v > 0 for v in p)


# ------------------------------------------------------------------ zonas
@pytest.mark.parametrize("zone", ZONES, ids=lambda z: z.zone_id)
def test_zone_profile_has_24_hours(zone):
    assert len(zone.profile) == 24


@pytest.mark.parametrize("zone", ZONES, ids=lambda z: z.zone_id)
def test_zone_id_is_a_slug(zone):
    assert zone.zone_id == zone.zone_id.lower()
    assert all(c.isalnum() or c == "-" for c in zone.zone_id)


@pytest.mark.parametrize("zone", ZONES, ids=lambda z: z.zone_id)
def test_zone_fleet_is_valid(zone):
    assert set(zone.fleet) <= set(VEHICLE_TYPES)
    assert all(n > 0 for n in zone.fleet.values())


@pytest.mark.parametrize("zone", ZONES, ids=lambda z: z.zone_id)
def test_zone_weights_are_positive(zone):
    assert zone.popularity > 0 and zone.attraction > 0


def test_zone_ids_are_unique():
    ids = [z.zone_id for z in ZONES]
    assert len(ids) == len(set(ids))


def test_zone_by_id_covers_all_zones():
    assert set(ZONE_BY_ID) == {z.zone_id for z in ZONES}


def test_zones_are_read_only():
    with pytest.raises(Exception):
        ZONES[0].zone_id = "otra"


def test_there_are_enough_zones_to_relocate_between():
    assert len(ZONES) >= 2


# -------------------------------------------------------------- parámetros
def test_probabilities_are_between_0_and_1():
    p = SimParams()
    for value in (p.p_reserve_after_search, p.p_confirm, p.p_cancel,
                  p.p_ride_without_reservation):
        assert 0 <= value <= 1


def test_ride_minutes_range_is_ordered():
    low, high = SimParams().ride_minutes
    assert 0 < low < high


def test_hotspot_leaves_fewer_available_than_the_threshold():
    # si no, el modo --hotspot no dispararía la regla de L5
    assert SimParams().hotspot_initial_available < HOTSPOT_MAX_AVAILABLE


def test_hotspot_demand_can_exceed_threshold():
    z = max(ZONES, key=lambda z: z.profile[8])
    peak = SimParams().searches_per_hour_per_zone * z.profile[8] * z.popularity
    assert peak * SimParams().hotspot_extra_demand > HOTSPOT_MIN_DEMAND_1H


def test_simconfig_instances_do_not_share_params():
    a, b = SimConfig(), SimConfig()
    a.params.users = 1
    assert b.params.users != 1