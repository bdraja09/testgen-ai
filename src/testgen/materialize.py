from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .data_materializer import ABSENT, materialize_body, materialize_value


def _cases(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        cases = payload.get("kept_cases", payload.get("cases"))
        if isinstance(cases, list):
            return cases
    raise ValueError("Le fichier d'entree doit contenir une liste de cas.")


def materialize_run(run_dir: str | Path, input_name: str = "deduplicated.json") -> dict[str, Any]:
    run_path = Path(run_dir)
    input_path = run_path / input_name
    cases = _cases(json.loads(input_path.read_text(encoding="utf-8-sig")))
    materialized: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for index, original in enumerate(cases):
        case_id = str(original.get("tc_id", f"<index-{index}>")) if isinstance(original, dict) else f"<index-{index}>"
        try:
            if not isinstance(original, dict):
                raise ValueError("Le cas doit etre un objet JSON.")
            case = json.loads(json.dumps(original, ensure_ascii=False))
            request = case.get("request")
            if not isinstance(request, dict):
                raise ValueError("request doit etre un objet.")
            body_spec = request.get("body_spec", {})
            if not isinstance(body_spec, dict):
                raise ValueError("request.body_spec doit etre un objet.")
            request["materialized_body"] = materialize_body(body_spec)
            params = request.get("path_params", {})
            if not isinstance(params, dict):
                raise ValueError("request.path_params doit etre un objet.")
            materialized_params: dict[str, Any] = {}
            for name, value in params.items():
                if isinstance(value, dict) and isinstance(value.get("kind"), str):
                    result = materialize_value(value)
                    if result is not ABSENT:
                        materialized_params[name] = result
                else:
                    materialized_params[name] = value
            request["path_params"] = materialized_params
            materialized.append(case)
        except (ValueError, TypeError, KeyError) as exc:
            failures.append({"tc_id": case_id, "reason": str(exc), "case": original})

    (run_path / "materialized_cases.json").write_text(
        json.dumps(materialized, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "run_id": run_path.name,
        "input": input_name,
        "submitted_case_count": len(cases),
        "materialized_case_count": len(materialized),
        "failed_case_count": len(failures),
        "failures": [{"tc_id": item["tc_id"], "reason": item["reason"]} for item in failures],
    }
    (run_path / "materialization_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
