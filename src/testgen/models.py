from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, Field, StrictInt

class Requirement(BaseModel):
    requirement_id: str
    original_requirement: str
    indice_technique_non_valide: str = ""
    source_dans_le_depot: str = ""
    strate: Literal["A", "B", "C", "D"]

class ValueSpec(BaseModel):
    kind: str
    length: StrictInt | None = None
    charset: str | None = None
    offset_days: StrictInt | None = None
    offset_years: StrictInt | None = None
    relative_to: str | None = None
    digits: StrictInt | None = None
    value: Any = None
    words: StrictInt | None = None
    forbidden_char: str | None = None
    non_digit_char: str | None = None
    position: StrictInt | None = None
    format: str | None = None
    pattern: str | None = None
    # Recursive structures are optional so flat specs from existing runs stay valid.
    fields: dict[str, ValueSpec] | None = None
    items: ValueSpec | None = None
    minimum: StrictInt | None = None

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
    expected_status: StrictInt | None = None  # a model may omit it on ambiguous cases; validation enforces it otherwise
    expected_result: str
    priority: Literal["high", "medium", "low"]
    valid: bool
    steps: list[TestStep] = Field(default_factory=list)
    oracle_source: Literal["requirement", "openapi", "ambiguous"] | None = None
    ambiguous: bool = False
    ambiguity_note: str | None = None
    execution_status: Literal["PASS", "FAIL", "A_ARBITRER"] | None = None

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
