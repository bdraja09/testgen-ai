from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .endpoint_catalog import EndpointCatalog
from .generate import _relevant_endpoints, _validate_cases
from .models import Requirement, TriageResult


def validate_run(requirements: list[Requirement], triage_results: list[TriageResult],
                 catalog: EndpointCatalog, run_dir: str | Path,
                 input_name: str = "generated.json") -> dict[str, Any]:
    run_path = Path(run_dir)
    input_path = run_path / input_name
    payload = json.loads(input_path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list):
        raise ValueError(f"{input_name} doit contenir une liste de cas.")

    requirement_map = {item.requirement_id: item for item in requirements}
    triage_map = {item.req_id: item for item in triage_results}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for index, case in enumerate(payload):
        case_id = str(case.get("tc_id", f"<index-{index}>")) if isinstance(case, dict) else f"<index-{index}>"
        req_id = str(case.get("req_id", "")) if isinstance(case, dict) else ""
        try:
            if not isinstance(case, dict):
                raise ValueError("Le cas doit etre un objet JSON.")
            requirement = requirement_map.get(req_id)
            if requirement is None:
                raise ValueError(f"Exigence inconnue: {req_id or '<vide>'}")
            triage = triage_map.get(req_id)
            if triage is None:
                raise ValueError(f"Triage absent pour {req_id}.")
            if triage.testability != "TESTABLE":
                raise ValueError(f"Exigence {req_id} marquee NON_TESTABLE.")
            entity, endpoints = catalog.for_requirement(requirement)
            endpoints = _relevant_endpoints(requirement, endpoints)
            result = _validate_cases(
                {"req_id": req_id, "batch_complete": True, "cases": [case]},
                requirement, triage, catalog, entity, endpoints,
            )
            accepted.append(result.cases[0].model_dump(mode="json"))
        except (ValidationError, ValueError, TypeError, KeyError) as exc:
            rejected.append({"tc_id": case_id, "req_id": req_id, "reason": str(exc), "case": case})

    accepted_by_req = Counter(str(case.get("req_id", "")) for case in accepted)
    rejected_by_req = Counter(str(case.get("req_id", "")) for case in rejected)
    (run_path / "validated_cases.json").write_text(
        json.dumps(accepted, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_path / "rejected.json").write_text(
        json.dumps(rejected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "run_id": run_path.name,
        "input": input_name,
        "submitted_case_count": len(payload),
        "accepted_case_count": len(accepted),
        "rejected_case_count": len(rejected),
        "accepted_by_requirement": dict(sorted(accepted_by_req.items())),
        "rejected_by_requirement": dict(sorted(rejected_by_req.items())),
        "rejections": [
            {"tc_id": item["tc_id"], "req_id": item["req_id"], "reason": item["reason"]}
            for item in rejected
        ],
    }
    (run_path / "validation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
