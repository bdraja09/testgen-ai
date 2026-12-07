from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any


_SPEC_FIELDS = (
    "kind", "length", "charset", "words", "forbidden_char", "non_digit_char",
    "position", "digits", "offset_days", "offset_years", "relative_to",
)
_INTEGER_FIELDS = {"length", "words", "position", "digits", "offset_days", "offset_years"}


def _read_references(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"ref_id", "req_id", "target_field", "expected_valid", "kind"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError("Colonnes absentes de reference_cases.csv : " + ", ".join(sorted(missing)))
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for line_number, raw in enumerate(reader, 2):
            ref_id = (raw.get("ref_id") or "").strip()
            if not ref_id or ref_id in seen:
                raise ValueError(f"ref_id vide ou duplique a la ligne {line_number}.")
            seen.add(ref_id)
            valid_text = (raw.get("expected_valid") or "").strip().lower()
            if valid_text not in {"true", "false"}:
                raise ValueError(f"expected_valid invalide a la ligne {line_number}: {valid_text}")
            row: dict[str, Any] = {
                "ref_id": ref_id,
                "req_id": (raw.get("req_id") or "").strip(),
                "target_field": (raw.get("target_field") or "").strip(),
                "expected_valid": valid_text == "true",
                "partition_key": (raw.get("partition_key") or "").strip(),
                "spec": {},
            }
            if not row["req_id"] or not row["target_field"]:
                raise ValueError(f"req_id et target_field sont obligatoires a la ligne {line_number}.")
            for name in _SPEC_FIELDS:
                value = (raw.get(name) or "").strip()
                if not value:
                    continue
                row["spec"][name] = int(value) if name in _INTEGER_FIELDS else value
            if row["spec"].get("kind") != (raw.get("kind") or "").strip():
                raise ValueError(f"kind invalide a la ligne {line_number}.")
            rows.append(row)
    if not rows:
        raise ValueError("reference_cases.csv ne contient aucun cas de reference.")
    return rows


def _target_spec(case: dict[str, Any], target_field: str) -> dict[str, Any] | None:
    request = case.get("request")
    current: Any = request.get("body_spec", {}) if isinstance(request, dict) else {}
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\[\d+\]", target_field)
    if not tokens or "".join(token.replace("[", "").replace("]", "") for token in tokens) == "":
        return None
    for token in tokens:
        if token.startswith("["):
            index = int(token[1:-1])
            if not isinstance(current, list) or index >= len(current):
                return None
            current = current[index]
        else:
            if not isinstance(current, dict) or token not in current:
                return None
            current = current[token]
    return current if isinstance(current, dict) else None


def _matches_reference(case: dict[str, Any], reference: dict[str, Any]) -> bool:
    if case.get("req_id") != reference["req_id"]:
        return False
    if bool(case.get("valid")) != reference["expected_valid"]:
        return False
    spec = _target_spec(case, reference["target_field"])
    if spec is None:
        return False
    return all(spec.get(key) == value for key, value in reference["spec"].items())


def compute_metrics(run_dir: str | Path, reference_path: str | Path) -> dict[str, Any]:
    run_path = Path(run_dir)
    validation = json.loads((run_path / "validation_report.json").read_text(encoding="utf-8-sig"))
    validated = json.loads((run_path / "validated_cases.json").read_text(encoding="utf-8-sig"))
    dedup_payload = json.loads((run_path / "deduplicated.json").read_text(encoding="utf-8-sig"))
    if not isinstance(validated, list):
        raise ValueError("validated_cases.json doit contenir une liste.")
    deduplicated = dedup_payload.get("kept_cases") if isinstance(dedup_payload, dict) else dedup_payload
    if not isinstance(deduplicated, list):
        raise ValueError("deduplicated.json doit contenir une liste ou un champ kept_cases.")
    references = _read_references(reference_path)
    matched_refs = [
        row for row in references
        if any(_matches_reference(case, row) for case in validated if isinstance(case, dict))
    ]
    matched_ids = {row["ref_id"] for row in matched_refs}
    per_requirement: dict[str, dict[str, Any]] = {}
    for req_id in sorted({row["req_id"] for row in references}):
        req_refs = [row for row in references if row["req_id"] == req_id]
        req_matches = sum(row["ref_id"] in matched_ids for row in req_refs)
        per_requirement[req_id] = {
            "reference_count": len(req_refs),
            "matched_count": req_matches,
            "recall": round(req_matches / len(req_refs), 4) if req_refs else None,
        }
    submitted = int(validation.get("submitted_case_count", len(validated)))
    accepted = int(validation.get("accepted_case_count", len(validated)))
    report = {
        "run_id": run_path.name,
        "quality": {
            "submitted_case_count": submitted,
            "accepted_case_count": accepted,
            "acceptance_rate": round(accepted / submitted, 4) if submitted else None,
        },
        "completeness": {
            "reference_case_count": len(references),
            "matched_reference_case_count": len(matched_refs),
            "recall": round(len(matched_refs) / len(references), 4) if references else None,
            "unmatched_ref_ids": [row["ref_id"] for row in references if row["ref_id"] not in matched_ids],
            "by_requirement": per_requirement,
        },
        "non_redundancy": {
            "validated_case_count": len(validated),
            "deduplicated_case_count": len(deduplicated),
            "rate": round(len(deduplicated) / len(validated), 4) if validated else None,
        },
    }
    (run_path / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def compare_metrics(before_path: str | Path, after_path: str | Path) -> dict[str, Any]:
    before = json.loads((Path(before_path) / "metrics.json").read_text(encoding="utf-8-sig"))
    after = json.loads((Path(after_path) / "metrics.json").read_text(encoding="utf-8-sig"))
    comparisons: dict[str, Any] = {}
    for section, key in (
        ("quality", "acceptance_rate"),
        ("completeness", "recall"),
        ("non_redundancy", "rate"),
    ):
        before_value = before.get(section, {}).get(key)
        after_value = after.get(section, {}).get(key)
        comparisons[section] = {
            "before": before_value,
            "after": after_value,
            "delta": round(after_value - before_value, 4)
            if isinstance(before_value, (int, float)) and isinstance(after_value, (int, float))
            else None,
        }
    return {
        "before_run_id": before.get("run_id"),
        "after_run_id": after.get("run_id"),
        "metrics": comparisons,
    }
