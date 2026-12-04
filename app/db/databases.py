"""Database adapters: SQLite (local dev and tests), PostgreSQL + pgvector, SAP HANA Cloud.

All three have the same small interface:
    fetch(sql, params)          -> list of tuples
    execute(sql, params)        -> None
    executemany(sql, rows)      -> None
    ping()                      -> True if the database answers
    create_schema()             -> create tables and indexes
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date

# ---------------------------------------------------------------------------
# Table definitions, one version per dialect
# ---------------------------------------------------------------------------
SCHEMA = {
    "sqlite": [
        """CREATE TABLE IF NOT EXISTS dim_city (
            city_id INTEGER PRIMARY KEY, city TEXT NOT NULL UNIQUE, county TEXT NOT NULL,
            province TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS fact_weather_daily (
            city_id INTEGER NOT NULL REFERENCES dim_city(city_id), obs_date TEXT NOT NULL,
            temp_mean_c REAL, temp_max_c REAL, temp_min_c REAL, precipitation_mm REAL,
            wind_max_kmh REAL, humidity_mean_pct REAL, PRIMARY KEY (city_id, obs_date))""",
        "CREATE INDEX IF NOT EXISTS idx_weather_date ON fact_weather_daily (obs_date, city_id)",
    ],
    "postgres": [
        "CREATE EXTENSION IF NOT EXISTS vector",
        """CREATE TABLE IF NOT EXISTS dim_city (
            city_id INTEGER PRIMARY KEY, city TEXT NOT NULL UNIQUE, county TEXT NOT NULL,
            province TEXT NOT NULL, latitude DOUBLE PRECISION NOT NULL, longitude DOUBLE PRECISION NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS fact_weather_daily (
            city_id INTEGER NOT NULL REFERENCES dim_city(city_id), obs_date DATE NOT NULL,
            temp_mean_c DOUBLE PRECISION, temp_max_c DOUBLE PRECISION, temp_min_c DOUBLE PRECISION,
            precipitation_mm DOUBLE PRECISION, wind_max_kmh DOUBLE PRECISION, humidity_mean_pct DOUBLE PRECISION,
            PRIMARY KEY (city_id, obs_date))""",
        # See docs/query-optimisation.md for why this index exists
        "CREATE INDEX IF NOT EXISTS idx_weather_date ON fact_weather_daily (obs_date, city_id)",
    ],
    "hana": [
        """CREATE COLUMN TABLE DIM_CITY (
            CITY_ID INTEGER PRIMARY KEY, CITY NVARCHAR(100) NOT NULL UNIQUE, COUNTY NVARCHAR(100) NOT NULL,
            PROVINCE NVARCHAR(50) NOT NULL, LATITUDE DOUBLE NOT NULL, LONGITUDE DOUBLE NOT NULL)""",
        """CREATE COLUMN TABLE FACT_WEATHER_DAILY (
            CITY_ID INTEGER NOT NULL, OBS_DATE DATE NOT NULL, TEMP_MEAN_C DOUBLE, TEMP_MAX_C DOUBLE,
            TEMP_MIN_C DOUBLE, PRECIPITATION_MM DOUBLE, WIND_MAX_KMH DOUBLE, HUMIDITY_MEAN_PCT DOUBLE,
            PRIMARY KEY (CITY_ID, OBS_DATE))""",
    ],
}


class Database:
    dialect = ""

    def fetch(self, sql: str, params: list | tuple = ()) -> list[tuple]:
        raise NotImplementedError

    def execute(self, sql: str, params: list | tuple = ()) -> None:
        raise NotImplementedError

    def executemany(self, sql: str, rows: list[tuple]) -> None:
        raise NotImplementedError

    def ping(self) -> bool:
        try:
            return self.fetch(self.ping_sql)[0][0] == 1
        except Exception:  # noqa: BLE001 - any failure means "not ready"
            return False

    ping_sql = "SELECT 1"

    def create_schema(self) -> None:
        for statement in SCHEMA[self.dialect]:
            self.execute(statement)

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
class SQLiteDatabase(Database):
    dialect = "sqlite"

    def __init__(self, path: str):
        # FastAPI runs normal endpoints in a thread pool, so share one connection with a lock
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()

    @staticmethod
    def _convert(params):
        return [p.isoformat() if isinstance(p, date) else p for p in params]

    def fetch(self, sql, params=()):
        with self._lock:
            return self._conn.execute(sql, self._convert(params)).fetchall()

    def execute(self, sql, params=()):
        with self._lock:
            self._conn.execute(sql, self._convert(params))
            self._conn.commit()

    def executemany(self, sql, rows):
        with self._lock:
            self._conn.executemany(sql, [self._convert(r) for r in rows])
            self._conn.commit()

    def close(self):
        self._conn.close()


# ---------------------------------------------------------------------------
class PostgresDatabase(Database):
    dialect = "postgres"

    def __init__(self, url: str, min_size: int = 2, max_size: int = 10):
        from psycopg_pool import ConnectionPool

        # A pool so many requests can run queries at the same time
        self.pool = ConnectionPool(url, min_size=min_size, max_size=max_size, kwargs={"autocommit": True}, open=True)

    def fetch(self, sql, params=()):
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()

    def execute(self, sql, params=()):
        with self.pool.connection() as conn:
            conn.execute(sql, params)

    def executemany(self, sql, rows):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.executemany(sql, rows)

    def close(self):
        self.pool.close()


# ---------------------------------------------------------------------------
class HanaDatabase(Database):
    """SAP HANA Cloud through the official hdbcli driver.

    The credentials come from the HANA service binding on SAP BTP
    (host, port, user, password, schema).
    """

    dialect = "hana"
    ping_sql = "SELECT 1 FROM DUMMY"

    def __init__(self, credentials: dict):
        self.credentials = credentials
        self._local = threading.local()  # one connection per worker thread

    def _connection(self):
        conn = getattr(self._local, "conn", None)
        if conn is None or not conn.isconnected():
            from hdbcli import dbapi

            c = self.credentials
            conn = dbapi.connect(
                address=c["host"],
                port=int(c["port"]),
                user=c["user"],
                password=c["password"],
                encrypt=True,
                sslValidateCertificate=True,
                currentSchema=c.get("schema"),
            )
            conn.setautocommit(True)
            self._local.conn = conn
        return conn

    def fetch(self, sql, params=()):
        cursor = self._connection().cursor()
        try:
            cursor.execute(sql, list(params))
            return [tuple(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def execute(self, sql, params=()):
        cursor = self._connection().cursor()
        try:
            cursor.execute(sql, list(params))
        finally:
            cursor.close()

    def executemany(self, sql, rows):
        cursor = self._connection().cursor()
        try:
            cursor.executemany(sql, [list(r) for r in rows])
        finally:
            cursor.close()

    def create_schema(self) -> None:
        # HANA has no CREATE TABLE IF NOT EXISTS, so check the catalog first
        existing = {row[0] for row in self.fetch("SELECT TABLE_NAME FROM TABLES WHERE SCHEMA_NAME = CURRENT_SCHEMA")}
        for statement in SCHEMA["hana"]:
            table = statement.split("TABLE", 1)[1].split("(", 1)[0].strip()
            if table not in existing:
                self.execute(statement)


def create_database(settings) -> Database:
    from ..config import bound_service

    if settings.db_backend == "sqlite":
        return SQLiteDatabase(settings.sqlite_path)
    if settings.db_backend == "postgres":
        return PostgresDatabase(settings.database_url)
    if settings.db_backend == "hana":
        credentials = bound_service("hana")
        if not credentials:
            raise RuntimeError("DB_BACKEND=hana but no HANA service is bound (VCAP_SERVICES)")
        return HanaDatabase(credentials)
    raise ValueError(f"unknown DB_BACKEND {settings.db_backend}")
