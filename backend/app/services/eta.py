"""ETA computation: haversine distance × 1.3 road factor ÷ 25 km/h (brief spec)."""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0
ROAD_FACTOR = 1.3          # straight-line → road distance
SPEED_KMH = 25.0           # city delivery speed assumption


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    rlat1, rlng1, rlat2, rlng2 = map(math.radians, (lat1, lng1, lat2, lng2))
    a = (math.sin((rlat2 - rlat1) / 2) ** 2
         + math.cos(rlat1) * math.cos(rlat2) * math.sin((rlng2 - rlng1) / 2) ** 2)
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def eta_mins(prep_time_mins: int, lat1: float, lng1: float,
             lat2: float, lng2: float) -> int:
    """Total ETA = prep + travel; travel = distance × 1.3 ÷ 25 km/h, rounded up."""
    travel_km = haversine_km(lat1, lng1, lat2, lng2) * ROAD_FACTOR
    travel_mins = travel_km / SPEED_KMH * 60.0
    return int(math.ceil(prep_time_mins + travel_mins))
