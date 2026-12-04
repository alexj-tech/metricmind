"""Load and validate the YAML semantic layer.

Pydantic checks the structure. Extra checks make sure every metric only lists
dimensions that exist, so a typo in the YAML fails at start-up, not at query time.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class Join(BaseModel):
    table: str
    alias: str
    condition: str  # not "on": YAML reads a bare "on" as the boolean true


class Fact(BaseModel):
    table: str
    alias: str
    time_column: str


class Model(BaseModel):
    fact: Fact
    joins: dict[str, Join] = {}


class Dimension(BaseModel):
    name: str = ""
    label: str
    description: str
    sql: str | dict[str, str]  # one expression, or one per database dialect
    join: str | None = None
    type: str = "string"

    def expression(self, dialect: str) -> str:
        if isinstance(self.sql, str):
            return self.sql
        if dialect not in self.sql:
            raise ValueError(f"dimension {self.name} has no SQL for dialect {dialect}")
        return self.sql[dialect]


class Metric(BaseModel):
    name: str = ""
    label: str
    description: str
    synonyms: list[str] = []
    sql: str
    unit: str
    decimals: int = Field(default=1, ge=0, le=6)
    dimensions: list[str]

    @field_validator("sql")
    @classmethod
    def single_expression(cls, value: str) -> str:
        # Metric SQL is an aggregate expression, never a full statement
        if ";" in value or "--" in value:
            raise ValueError("metric SQL must be a single expression")
        return value

    def search_text(self) -> str:
        """Text used to build the embedding for natural-language search."""
        # The label and synonyms are short and precise, so they are listed before the description
        return f"{self.label}. {'. '.join(self.synonyms)}. {self.description}"


class SemanticLayer(BaseModel):
    version: int
    model: Model
    dimensions: dict[str, Dimension]
    metrics: dict[str, Metric]

    @model_validator(mode="after")
    def check_references(self) -> SemanticLayer:
        for name, dim in self.dimensions.items():
            if not NAME_PATTERN.match(name):
                raise ValueError(f"bad dimension name: {name}")
            dim.name = name
            if dim.join and dim.join not in self.model.joins:
                raise ValueError(f"dimension {name} uses unknown join {dim.join}")
        for name, metric in self.metrics.items():
            if not NAME_PATTERN.match(name):
                raise ValueError(f"bad metric name: {name}")
            metric.name = name
            unknown = set(metric.dimensions) - set(self.dimensions)
            if unknown:
                raise ValueError(f"metric {name} lists unknown dimensions {sorted(unknown)}")
        return self

    def metric(self, name: str) -> Metric:
        if name not in self.metrics:
            raise KeyError(name)
        return self.metrics[name]


def load_semantic_layer(path: str | Path) -> SemanticLayer:
    with open(path, encoding="utf-8") as f:
        return SemanticLayer.model_validate(yaml.safe_load(f))
