"""FastAPI application: wiring, structured logging, errors and health checks."""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api.routes import v1, v2
from .config import Settings, get_settings
from .db.databases import create_database
from .nlq import QuestionError
from .semantic.layer import load_semantic_layer
from .service import MetricService
from .sql_builder import QueryError


# ---------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    """One JSON object per line. SAP BTP's Application Logging service and most log tools can parse it."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpx2", "uvicorn.access"):  # we write our own access log
        logging.getLogger(noisy).setLevel(logging.WARNING)


log = logging.getLogger("metricmind")


# ---------------------------------------------------------------- errors
def problem(status: int, title: str, detail, request: Request) -> JSONResponse:
    """RFC 7807 'problem details' error body, the same shape for every error."""
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": "about:blank",
            "title": title,
            "status": status,
            "detail": detail,
            "instance": str(request.url.path),
            "request_id": getattr(request.state, "request_id", None),
        },
    )


def _seed_if_empty(db) -> None:
    from scripts.seed import seed

    try:
        empty = db.fetch("SELECT COUNT(*) FROM dim_city")[0][0] == 0
    except Exception:  # noqa: BLE001 - the table does not exist yet
        empty = True
    if empty:
        rows = seed(db)
        log.info("seeded empty database", extra={"fields": {"rows": rows}})


def create_app(settings: Settings | None = None, service: MetricService | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if service is None:
            db = create_database(settings)
            if settings.seed_if_empty:
                _seed_if_empty(db)
            layer = load_semantic_layer(settings.semantic_layer_path)
            app.state.service = MetricService(layer, db, settings.today)
        else:
            app.state.service = service
        app.state.service.start()
        log.info(
            "started",
            extra={
                "fields": {
                    "db": app.state.service.db.dialect,
                    "auth": settings.auth_mode,
                    "metrics": len(app.state.service.layer.metrics),
                }
            },
        )
        yield
        if service is None:  # close only what we opened ourselves
            app.state.service.db.close()

    app = FastAPI(
        title="MetricMind",
        version=__version__,
        description="Headless metrics API: a YAML semantic layer, safe SQL generation, versioned REST endpoints "
        "and natural-language metric search for applications and AI agents.",
        lifespan=lifespan,
    )
    app.dependency_overrides[get_settings] = lambda: settings

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id", uuid.uuid4().hex)
        started = time.perf_counter()
        response = await call_next(request)
        duration = round((time.perf_counter() - started) * 1000, 2)
        response.headers["x-request-id"] = request.state.request_id
        log.info(
            "request",
            extra={
                "fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": duration,
                    "request_id": request.state.request_id,
                    "user": getattr(request.state, "user", None),
                }
            },
        )
        return response

    @app.exception_handler(QueryError)
    async def query_error(request: Request, exc: QueryError):
        return problem(400, "Invalid query", str(exc), request)

    @app.exception_handler(QuestionError)
    async def question_error(request: Request, exc: QuestionError):
        return problem(422, "Question not understood", str(exc), request)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        response = problem(exc.status_code, "Request failed", exc.detail, request)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return problem(422, "Validation failed", errors, request)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        log.exception("unexpected error", extra={"fields": {"request_id": request.state.request_id}})
        return problem(500, "Internal error", "something went wrong, see the logs", request)

    @app.get("/health", tags=["health"], summary="Liveness: the process is running")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/health/ready", tags=["health"], summary="Readiness: the database answers")
    def ready(request: Request):
        ok = request.app.state.service.db.ping()
        return JSONResponse(status_code=200 if ok else 503, content={"status": "ready" if ok else "not ready"})

    app.include_router(v1)
    app.include_router(v2)
    app.openapi = lambda: _openapi_with_problems(app)
    return app


PROBLEM_SCHEMA = {
    "title": "Problem",
    "type": "object",
    "description": "RFC 7807 problem details",
    "required": ["type", "title", "status", "detail", "instance"],
    "properties": {
        "type": {"type": "string"},
        "title": {"type": "string"},
        "status": {"type": "integer"},
        "detail": {},
        "instance": {"type": "string"},
        "request_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
}
ERROR_DESCRIPTIONS = {
    "400": "Body is not valid JSON, or the request is not allowed by the semantic layer",
    "401": "Missing or invalid token",
    "403": "Token does not have the needed scope",
    "422": "Validation failed",
}


def _openapi_with_problems(app: FastAPI) -> dict:
    """Document every error as application/problem+json, which is what the API really returns."""
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    spec = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    schemas = spec.setdefault("components", {}).setdefault("schemas", {})
    schemas["Problem"] = PROBLEM_SCHEMA
    for name in ("HTTPValidationError", "ValidationError"):
        schemas.pop(name, None)
    problem_content = {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}}

    for path, item in spec["paths"].items():
        for operation in item.values():
            responses = operation.setdefault("responses", {})
            secured = "security" in operation
            codes = set(responses) | {"422"}
            if secured:
                codes |= {"401", "403"}
            if "requestBody" in operation:
                codes.add("400")  # the body is not valid JSON at all
            if path.startswith("/health"):
                codes.discard("422")
            for code in sorted(codes):
                if code.startswith("4") or code.startswith("5"):
                    description = responses.get(code, {}).get("description") or ERROR_DESCRIPTIONS.get(code, "Error")
                    responses[code] = {"description": description, "content": problem_content}
    app.openapi_schema = spec
    return spec


app = create_app()
