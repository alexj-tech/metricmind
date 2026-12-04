"""HTTP endpoints. v1 stays stable for existing clients, v2 adds new features."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from ..auth import User, require_scope
from ..service import MetricService
from ..sql_builder import MetricQuery
from .models import (
    AskRequestV2,
    AskResponseV2,
    DimensionV2,
    InterpretationV2,
    MetricDetailV1,
    MetricPageV2,
    MetricSummaryV1,
    MetricV2,
    QueryMetaV2,
    QueryRequestV1,
    QueryRequestV2,
    QueryResponseV1,
    QueryResponseV2,
    SearchHitV2,
    SearchResponseV2,
)


def reject_unknown_query_params(request: Request) -> None:
    """A typo like ?limt=5 should be an error, not silently ignored."""
    allowed, todo = set(), [request.scope["route"].dependant]
    while todo:  # walk the endpoint and all its dependencies
        dependant = todo.pop()
        allowed |= {p.alias for p in dependant.query_params}
        todo.extend(dependant.dependencies)
    unknown = sorted(set(request.query_params.keys()) - allowed)
    if unknown:
        raise HTTPException(422, detail=f"unknown query parameter(s): {unknown}")


def get_service(request: Request) -> MetricService:
    return request.app.state.service


def _metric_or_404(service: MetricService, name: str):
    if name not in service.layer.metrics:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"metric '{name}' does not exist")
    return service.layer.metrics[name]


# ===================================================================== v1
v1 = APIRouter(prefix="/v1", tags=["v1 (stable)"], dependencies=[Depends(reject_unknown_query_params)])


@v1.get("/metrics", response_model=list[MetricSummaryV1], summary="List all metrics")
def list_metrics_v1(service: MetricService = Depends(get_service), _: User = Depends(require_scope("Read"))):
    return [
        MetricSummaryV1(name=m.name, label=m.label, description=m.description, unit=m.unit)
        for m in service.layer.metrics.values()
    ]


@v1.get(
    "/metrics/{name}",
    response_model=MetricDetailV1,
    summary="Get one metric",
    responses={404: {"description": "Unknown metric"}},
)
def get_metric_v1(name: str, service: MetricService = Depends(get_service), _: User = Depends(require_scope("Read"))):
    m = _metric_or_404(service, name)
    return MetricDetailV1(name=m.name, label=m.label, description=m.description, unit=m.unit, dimensions=m.dimensions)


@v1.post(
    "/query",
    response_model=QueryResponseV1,
    summary="Query a metric",
    responses={400: {"description": "Request not allowed by the semantic layer"}},
)
def query_v1(
    body: QueryRequestV1, service: MetricService = Depends(get_service), _: User = Depends(require_scope("Read"))
):
    result = service.run(MetricQuery(**body.model_dump()))
    metric = service.layer.metrics[body.metric]
    return QueryResponseV1(metric=metric.name, unit=metric.unit, columns=result.built.columns, rows=result.rows)


# ===================================================================== v2
v2 = APIRouter(prefix="/v2", tags=["v2"], dependencies=[Depends(reject_unknown_query_params)])


def _metric_v2(service: MetricService, m) -> MetricV2:
    dims = [service.layer.dimensions[d] for d in m.dimensions]
    return MetricV2(
        name=m.name,
        label=m.label,
        description=m.description,
        unit=m.unit,
        synonyms=m.synonyms,
        dimensions=[DimensionV2(name=d.name, label=d.label, description=d.description, type=d.type) for d in dims],
    )


def _meta(service: MetricService, metric_name: str, result, user: User) -> QueryMetaV2:
    metric = service.layer.metrics[metric_name]
    return QueryMetaV2(
        metric=metric.name,
        unit=metric.unit,
        row_count=len(result.rows),
        duration_ms=result.duration_ms,
        sql=result.built.sql if user.has("Admin") else None,  # SQL is only shown to admins
    )


@v2.get("/metrics", response_model=MetricPageV2, summary="List metrics with their dimensions (paged)")
def list_metrics_v2(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    service: MetricService = Depends(get_service),
    _: User = Depends(require_scope("Read")),
):
    metrics = list(service.layer.metrics.values())
    page = metrics[offset : offset + limit]
    return MetricPageV2(items=[_metric_v2(service, m) for m in page], total=len(metrics), limit=limit, offset=offset)


@v2.get(
    "/metrics/{name}",
    response_model=MetricV2,
    summary="Get one metric with its dimensions",
    responses={404: {"description": "Unknown metric"}},
)
def get_metric_v2(name: str, service: MetricService = Depends(get_service), _: User = Depends(require_scope("Read"))):
    return _metric_v2(service, _metric_or_404(service, name))


@v2.post(
    "/query",
    response_model=QueryResponseV2,
    summary="Query a metric with sorting and limits",
    responses={400: {"description": "Request not allowed by the semantic layer"}},
)
def query_v2(
    body: QueryRequestV2, service: MetricService = Depends(get_service), user: User = Depends(require_scope("Read"))
):
    query = MetricQuery(
        metric=body.metric,
        dimensions=body.dimensions,
        filters=body.filters,
        start_date=body.start_date,
        end_date=body.end_date,
        order_by=body.order_by,
        descending=body.order == "desc",
        limit=body.limit,
    )
    result = service.run(query)
    return QueryResponseV2(data=result.rows, meta=_meta(service, body.metric, result, user))


@v2.get("/search", response_model=SearchResponseV2, summary="Find metrics with a natural-language search")
def search_v2(
    q: str = Query(..., min_length=2, max_length=200, examples=["how much rain"]),
    k: int = Query(3, ge=1, le=10),
    service: MetricService = Depends(get_service),
    _: User = Depends(require_scope("Read")),
):
    hits = []
    for name, score in service.search.search(q, k):
        m = service.layer.metrics[name]
        hits.append(SearchHitV2(name=name, label=m.label, description=m.description, score=round(score, 4)))
    return SearchResponseV2(query=q, results=hits)


@v2.post(
    "/ask",
    response_model=AskResponseV2,
    summary="Ask a question in plain English",
    responses={422: {"description": "The question could not be matched to a metric"}},
)
def ask_v2(
    body: AskRequestV2, service: MetricService = Depends(get_service), user: User = Depends(require_scope("Read"))
):
    interpretation, result, answer = service.ask(body.question)
    q = interpretation.query
    return AskResponseV2(
        question=body.question,
        answer=answer,
        interpretation=InterpretationV2(
            metric=q.metric,
            dimensions=q.dimensions,
            filters=q.filters,
            start_date=q.start_date,
            end_date=q.end_date,
            order_by=q.order_by,
            order="desc" if q.descending else "asc",
            limit=q.limit,
            period=interpretation.period,
            match_score=round(interpretation.score, 4),
            notes=interpretation.notes,
        ),
        data=result.rows,
        meta=_meta(service, q.metric, result, user),
    )


@v2.post("/admin/reindex", summary="Rebuild the vector index from the semantic layer")
def reindex_v2(service: MetricService = Depends(get_service), _: User = Depends(require_scope("Admin"))):
    return {"indexed": service.search.reindex()}
