from datetime import UTC, date, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.databases import SQLiteDatabase
from app.main import create_app
from app.semantic.layer import load_semantic_layer
from app.service import MetricService
from scripts.seed import seed

TODAY = date(2026, 12, 4)
LAST_DAY = TODAY - timedelta(1)


@pytest.fixture(scope="session")
def layer():
    return load_semantic_layer(Settings().semantic_layer_path)


@pytest.fixture(scope="session")
def sqlite_db(tmp_path_factory):
    db = SQLiteDatabase(str(tmp_path_factory.mktemp("data") / "test.db"))
    seed(db, years=2, end=LAST_DAY)
    return db


@pytest.fixture(scope="session")
def service(layer, sqlite_db):
    svc = MetricService(layer, sqlite_db, lambda: TODAY)
    svc.start()
    return svc


def make_app(service, auth_mode="off", public_key=""):
    settings = Settings(
        db_backend="sqlite",
        auth_mode=auth_mode,
        local_jwt_public_key=public_key,
        log_level="WARNING",
        today_override=TODAY.isoformat(),
    )
    app = create_app(settings=settings, service=service)
    app.state.service = service  # also set it here for tools that do not run the lifespan
    return app


@pytest.fixture
def client(service):
    with TestClient(make_app(service)) as c:
        yield c


# ---------------------------------------------------------------- auth helpers
@pytest.fixture(scope="session")
def rsa_keys():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private, public_pem


@pytest.fixture
def make_token(rsa_keys):
    private, _ = rsa_keys

    def _make(scopes=("Read",), expires_in=300, issuer="metricmind-local", audience="metricmind", key=private):
        now = datetime.now(UTC)
        claims = {
            "sub": "alex",
            "iss": issuer,
            "aud": audience,
            "iat": now,
            "exp": now + timedelta(seconds=expires_in),
            "scope": [f"metricmind.{s}" for s in scopes],
        }
        return jwt.encode(claims, key, algorithm="RS256")

    return _make


@pytest.fixture
def secure_client(service, rsa_keys):
    with TestClient(make_app(service, auth_mode="local", public_key=rsa_keys[1])) as c:
        yield c
