"""Settings. Locally they come from environment variables.

On SAP BTP (Cloud Foundry) the platform puts the credentials of bound services
(XSUAA, HANA Cloud) into the VCAP_SERVICES environment variable. We read the
HANA and XSUAA credentials from there, so no secrets live in the code.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _vcap_services() -> dict:
    return json.loads(os.getenv("VCAP_SERVICES", "{}"))


def bound_service(label: str) -> dict | None:
    """Return the credentials of the first bound service with this label (for example 'xsuaa' or 'hana')."""
    for services in _vcap_services().values():
        for service in services:
            if service.get("label") == label or label in service.get("tags", []):
                return service.get("credentials", {})
    return None


@dataclass
class Settings:
    # sqlite | postgres | hana. On BTP with a bound HANA service, hana is chosen automatically.
    db_backend: str = field(
        default_factory=lambda: os.getenv("DB_BACKEND", "hana" if bound_service("hana") else "sqlite")
    )
    sqlite_path: str = field(default_factory=lambda: os.getenv("SQLITE_PATH", str(BASE_DIR.parent / "metricmind.db")))
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL", "postgresql://metricmind:metricmind@localhost:5432/metricmind"
        )
    )

    # off | local | xsuaa. off is only for local development.
    auth_mode: str = field(default_factory=lambda: os.getenv("AUTH_MODE", "xsuaa" if bound_service("xsuaa") else "off"))
    xsappname: str = field(default_factory=lambda: os.getenv("XSAPPNAME", "metricmind"))
    # Used only in AUTH_MODE=local: public key (PEM) that signs test/dev tokens
    local_jwt_public_key: str = field(default_factory=lambda: os.getenv("LOCAL_JWT_PUBLIC_KEY", ""))
    local_jwt_issuer: str = field(default_factory=lambda: os.getenv("LOCAL_JWT_ISSUER", "metricmind-local"))

    semantic_layer_path: str = field(
        default_factory=lambda: os.getenv("SEMANTIC_LAYER", str(BASE_DIR / "semantic" / "metrics.yaml"))
    )
    # "today" for relative dates like "yesterday". Can be fixed for demos and tests.
    today_override: str | None = field(default_factory=lambda: os.getenv("TODAY"))

    # Create the tables and load demo data when the database is empty (handy on a fresh BTP deploy)
    seed_if_empty: bool = field(default_factory=lambda: os.getenv("SEED_IF_EMPTY", "false").lower() == "true")

    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))

    def today(self) -> date:
        return date.fromisoformat(self.today_override) if self.today_override else date.today()


@lru_cache
def get_settings() -> Settings:
    return Settings()
