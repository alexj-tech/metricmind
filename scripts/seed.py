"""Create the tables and load weather data.

The data is SYNTHETIC: it is generated to look like Irish weather (seasons,
milder coasts, wetter west), with a fixed random seed so every run gives the
same numbers. Real cities, counties and coordinates are used for the dimension.

    python -m scripts.seed                      # 40 towns, 3 years up to yesterday
    python -m scripts.seed --years 15           # bigger data set for benchmarks
    DB_BACKEND=postgres python -m scripts.seed
"""

from __future__ import annotations

import argparse
import math
import random
from datetime import date, timedelta

from app.config import get_settings
from app.db.databases import create_database

# (city, county, province, latitude, longitude)
CITIES = [
    ("Dublin", "Dublin", "Leinster", 53.35, -6.26),
    ("Cork", "Cork", "Munster", 51.90, -8.47),
    ("Galway", "Galway", "Connacht", 53.27, -9.06),
    ("Limerick", "Limerick", "Munster", 52.66, -8.63),
    ("Waterford", "Waterford", "Munster", 52.26, -7.11),
    ("Kilkenny", "Kilkenny", "Leinster", 52.65, -7.25),
    ("Sligo", "Sligo", "Connacht", 54.27, -8.47),
    ("Athlone", "Westmeath", "Leinster", 53.42, -7.94),
    ("Drogheda", "Louth", "Leinster", 53.72, -6.35),
    ("Dundalk", "Louth", "Leinster", 54.00, -6.40),
    ("Tralee", "Kerry", "Munster", 52.27, -9.70),
    ("Killarney", "Kerry", "Munster", 52.06, -9.50),
    ("Letterkenny", "Donegal", "Ulster", 54.95, -7.73),
    ("Ennis", "Clare", "Munster", 52.84, -8.98),
    ("Wexford", "Wexford", "Leinster", 52.34, -6.46),
    ("Carlow", "Carlow", "Leinster", 52.84, -6.93),
    ("Castlebar", "Mayo", "Connacht", 53.86, -9.30),
    ("Westport", "Mayo", "Connacht", 53.80, -9.52),
    ("Mullingar", "Westmeath", "Leinster", 53.53, -7.34),
    ("Navan", "Meath", "Leinster", 53.65, -6.68),
    ("Naas", "Kildare", "Leinster", 53.22, -6.66),
    ("Portlaoise", "Laois", "Leinster", 53.03, -7.30),
    ("Tullamore", "Offaly", "Leinster", 53.27, -7.49),
    ("Clonmel", "Tipperary", "Munster", 52.36, -7.70),
    ("Thurles", "Tipperary", "Munster", 52.68, -7.81),
    ("Cavan", "Cavan", "Ulster", 53.99, -7.36),
    ("Monaghan", "Monaghan", "Ulster", 54.25, -6.97),
    ("Longford", "Longford", "Leinster", 53.73, -7.80),
    ("Roscommon", "Roscommon", "Connacht", 53.63, -8.19),
    ("Carrick-on-Shannon", "Leitrim", "Connacht", 53.95, -8.09),
    ("Wicklow", "Wicklow", "Leinster", 52.98, -6.04),
    ("Bray", "Wicklow", "Leinster", 53.20, -6.10),
    ("Arklow", "Wicklow", "Leinster", 52.80, -6.15),
    ("Dungarvan", "Waterford", "Munster", 52.09, -7.62),
    ("Bantry", "Cork", "Munster", 51.68, -9.45),
    ("Mallow", "Cork", "Munster", 52.13, -8.65),
    ("Clifden", "Galway", "Connacht", 53.49, -10.02),
    ("Tuam", "Galway", "Connacht", 53.51, -8.85),
    ("Donegal", "Donegal", "Ulster", 54.65, -8.11),
    ("Nenagh", "Tipperary", "Munster", 52.86, -8.20),
]


def weather_rows(city_id: int, lat: float, lon: float, start: date, end: date, rng: random.Random):
    """Yield one synthetic row per day for one city."""
    west = (-lon - 6.0) / 4.0  # 0 on the east coast, about 1 in the far west
    north = (lat - 51.5) / 3.5  # 0 in the south, about 1 in the north
    day = start
    while day <= end:
        season = math.cos(2 * math.pi * (day.timetuple().tm_yday - 200) / 365.25)  # 1 in mid July
        mean = 10.0 + 5.5 * season - 1.2 * north + 0.5 * west + rng.gauss(0, 1.8)
        spread = 6.0 + 2.0 * season - 2.0 * west + abs(rng.gauss(0, 1))
        rain_chance = 0.45 + 0.25 * west - 0.1 * season
        rain = round(rng.expovariate(1 / (4 + 4 * west)), 1) if rng.random() < rain_chance else 0.0
        wind = max(5.0, 25 + 10 * west - 6 * season + rng.gauss(0, 9))
        humidity = min(100.0, 78 + 8 * west + rng.gauss(0, 6) + (6 if rain else 0))
        yield (
            city_id,
            day,
            round(mean, 1),
            round(mean + spread / 2, 1),
            round(mean - spread / 2, 1),
            rain,
            round(wind, 1),
            round(humidity, 1),
        )
        day += timedelta(1)


def seed(db, years: int = 3, end: date | None = None, seed_value: int = 2026) -> int:
    end = end or date.today() - timedelta(1)
    start = end - timedelta(days=int(365.25 * years))
    rng = random.Random(seed_value)
    ph = "%s" if db.dialect == "postgres" else "?"

    db.create_schema()
    db.execute("DELETE FROM fact_weather_daily")
    db.execute("DELETE FROM dim_city")
    db.executemany(
        f"INSERT INTO dim_city (city_id, city, county, province, latitude, longitude) VALUES ({', '.join([ph] * 6)})",
        [(i + 1, *c) for i, c in enumerate(CITIES)],
    )
    total = 0
    insert = (
        "INSERT INTO fact_weather_daily (city_id, obs_date, temp_mean_c, temp_max_c, temp_min_c, "
        f"precipitation_mm, wind_max_kmh, humidity_mean_pct) VALUES ({', '.join([ph] * 8)})"
    )
    for i, (_city, _county, _province, lat, lon) in enumerate(CITIES):
        rows = list(weather_rows(i + 1, lat, lon, start, end, rng))
        db.executemany(insert, rows)
        total += len(rows)
    if db.dialect == "postgres":
        db.execute("ANALYZE dim_city")  # fresh statistics so the planner makes good choices
        db.execute("ANALYZE fact_weather_daily")
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Load synthetic Irish weather data")
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--end", type=date.fromisoformat, default=None, help="last day (default: yesterday)")
    args = parser.parse_args()
    db = create_database(get_settings())
    rows = seed(db, args.years, args.end)
    print(f"loaded {len(CITIES)} cities and {rows} daily rows into {db.dialect}")
    db.close()


if __name__ == "__main__":
    main()
