from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .models import Requirement


def _normalized_text(value: Any) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value).casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def _json_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _exact_signature(case: dict[str, Any]) -> str:
    request = case.get("request") if isinstance(case.get("request"), dict) else {}
    semantic = {
        "req_id": case.get("req_id"),
        "method": str(request.get("method", "")).upper(),
        "path": request.get("path"),
        "path_params": request.get("path_params", {}),
        "body_spec": request.get("body_spec", {}),
        "headers": request.get("headers", {}),
        "auth_profile": request.get("auth_profile"),
        "preconditions": _normalized_text(case.get("preconditions", "")),
        "expected_status": case.get("expected_status"),
        "valid": case.get("valid"),
        "ambiguous": case.get("ambiguous", False),
        "ambiguity_note": _normalized_text(case.get("ambiguity_note", "")),
    }
    return _json_value(semantic)


def _focus_field(requirement: dict[str, Any]) -> str | None:
    source = str(requirement.get("source_dans_le_depot", ""))
    match = re.search(r"\((?:[^.()]+\.)?([A-Za-z][A-Za-z0-9_]*)\)", source)
    return match.group(1) if match else None


def _similarity_signature(case: dict[str, Any], focus_field: str | None) -> tuple[Any, ...]:
    request = case.get("request") if isinstance(case.get("request"), dict) else {}
    body_spec = request.get("body_spec", {})
    focus_spec = body_spec.get(focus_field) if focus_field and isinstance(body_spec, dict) else None
    return (
        str(case.get("req_id", "")),
        str(request.get("method", "")).upper(),
        str(request.get("path", "")),
        _json_value(request.get("path_params", {})),
        _json_value(request.get("headers", {})),
        request.get("auth_profile"),
        _normalized_text(case.get("preconditions", "")),
        case.get("expected_status"),
        bool(case.get("valid")),
        bool(case.get("ambiguous")),
        _json_value(focus_spec) if focus_spec is not None else _json_value(body_spec),
    )


def _description(case: dict[str, Any]) -> str:
    return _normalized_text(" ".join((
        str(case.get("title", "")),
        str(case.get("partition", "")),
        str(case.get("expected_result", "")),
    )))


def deduplicate_run(run_dir: str | Path, requirements: list[Requirement],
                    similarity_threshold: float = 0.9) -> dict[str, Any]:
    if not 0.0 < similarity_threshold <= 1.0:
        raise ValueError("Le seuil de similarite doit etre superieur a 0 et inferieur ou egal a 1.")
    run_path = Path(run_dir)
    cases = json.loads((run_path / "validated_cases.json").read_text(encoding="utf-8-sig"))
    if not isinstance(cases, list):
        raise ValueError("validated_cases.json doit contenir une liste de cas.")
    requirement_map = {item.requirement_id: item for item in requirements}

    kept: list[dict[str, Any]] = []
    duplicate_groups: list[dict[str, Any]] = []
    exact_index: dict[str, int] = {}
    exact_count = 0
    similar_count = 0
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("validated_cases.json contient un cas qui n'est pas un objet JSON.")
        signature = _exact_signature(case)
        if signature in exact_index:
            kept_case = kept[exact_index[signature]]
            duplicate_groups.append({
                "kind": "exact",
                "kept_tc_id": kept_case.get("tc_id"),
                "duplicates": [case],
            })
            exact_count += 1
            continue

        match: tuple[int, float] | None = None
        requirement = requirement_map.get(str(case.get("req_id", "")))
        focus_field = _focus_field({
            "source_dans_le_depot": requirement.source_dans_le_depot if requirement else ""
        })
        candidate_signature = _similarity_signature(case, focus_field)
        for index, kept_case in enumerate(kept):
            kept_requirement = requirement_map.get(str(kept_case.get("req_id", "")))
            kept_focus = _focus_field({
                "source_dans_le_depot": kept_requirement.source_dans_le_depot if kept_requirement else ""
            })
            if candidate_signature != _similarity_signature(kept_case, kept_focus):
                continue
            ratio = SequenceMatcher(None, _description(case), _description(kept_case)).ratio()
            if ratio >= similarity_threshold and (match is None or ratio > match[1]):
                match = (index, ratio)
        if match is not None:
            kept_case = kept[match[0]]
            duplicate_groups.append({
                "kind": "similar",
                "kept_tc_id": kept_case.get("tc_id"),
                "similarity": round(match[1], 4),
                "duplicates": [case],
            })
            similar_count += 1
            continue
        exact_index[signature] = len(kept)
        kept.append(case)

    result = {
        "kept_cases": kept,
        "duplicate_groups": duplicate_groups,
        "similarity_threshold": similarity_threshold,
    }
    (run_path / "deduplicated.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    total = len(cases)
    report = {
        "run_id": run_path.name,
        "similarity_threshold": similarity_threshold,
        "before_count": total,
        "after_count": len(kept),
        "removed_exact_count": exact_count,
        "removed_similar_count": similar_count,
        "removed_count": exact_count + similar_count,
        "non_redundancy_rate": round(len(kept) / total, 4) if total else None,
        "duplicate_groups": duplicate_groups,
    }
    (run_path / "dedup_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
