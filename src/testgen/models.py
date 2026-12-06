from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, Field

class Requirement(BaseModel):
    requirement_id: str
    original_requirement: str
    indice_technique_non_valide: str = ""
    source_dans_le_depot: str = ""
    strate: Literal["A", "B", "C", "D"]

class ValueSpec(BaseModel):
    kind: str
    length: int | None = None
    charset: str | None = None
    offset_days: int | None = None
    offset_years: int | None = None
    relative_to: str | None = None
    digits: int | None = None
    value: Any = None

class RequestSpec(BaseModel):
    method: str
    path: str
    path_params: dict[str, Any] = Field(default_factory=dict)
    body_spec: dict[str, ValueSpec] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    auth_profile: str = "anonymous"

class TestStep(BaseModel):
    action: str
    expected_result: str

class TestCase(BaseModel):
    tc_id: str
    req_id: str
    title: str
    technique: str
    partition: str
    preconditions: str = ""
    request: RequestSpec
    expected_status: int
    expected_result: str
    priority: Literal["high", "medium", "low"]
    valid: bool
    steps: list[TestStep] = Field(default_factory=list)

class TriageResult(BaseModel):
    req_id: str
    testability: Literal["TESTABLE", "NON_TESTABLE"]
    technique: Literal["valeurs_limites_partitions", "table_decision", "partitions", "aucune"]
    justification: str
    reformulation: str | None = None
    hint_agreement: bool | None = None

class RunReport(BaseModel):
    run_id: str
    model: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    llm_calls: int = 0
    duration_seconds: float = 0.0
