from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from .models import Requirement

CSV_COLUMNS = [
    "tc_id", "req_id", "titre", "technique", "partition", "valide",
    "pr\u00e9conditions", "m\u00e9thode", "chemin", "corps mat\u00e9rialis\u00e9",
    "statut attendu", "r\u00e9sultat attendu", "priorit\u00e9",
]
CASE_FILES = ("materialized_cases.json", "deduplicated.json", "dedup.json", "validated_cases.json", "cases.json", "testcases.json")
IMPORTANCE = {"high": 3, "medium": 2, "low": 1}


class ExportError(RuntimeError):
    """Raised when the run has no usable retained-case input."""


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _unwrap_cases(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("kept_cases", "retained_cases", "kept", "cases", "test_cases"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise ExportError("Le fichier des cas doit contenir une liste ou un champ cases/kept_cases.")


def _case_id(case: Any) -> str:
    return str(case.get("tc_id", "<sans tc_id>")) if isinstance(case, dict) else "<cas illisible>"


def _body_for_export(case: dict[str, Any]) -> Any:
    request = case.get("request") or {}
    if not isinstance(request, dict):
        return None
    for value in (request.get("materialized_body"), request.get("body_materialized"), case.get("materialized_body"), case.get("body_materialized"), request.get("body"), case.get("body")):
        if value is not None:
            return value
    return None


def _body_text(body: Any) -> str:
    if body is None:
        return ""
    if isinstance(body, str):
        return body
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _short_display(text: str, limit: int = 120) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [longueur r\u00e9elle : {len(text)} caract\u00e8res]"


def _path_for_export(case: dict[str, Any]) -> str:
    request = case.get("request") or {}
    path = str(request.get("path", case.get("path", "")))
    params = request.get("path_params", {}) or {}
    for name, value in params.items():
        path = path.replace("{" + str(name) + "}", str(value))
    return path


def _method(case: dict[str, Any]) -> str:
    request = case.get("request") or {}
    return str(request.get("method", case.get("method", ""))).upper()


def _technique_keywords(technique: str) -> list[str]:
    normalized = technique.lower()
    result: list[str] = []
    if "limite" in normalized or "boundary" in normalized:
        result.append("valeur_limite")
    if "partition" in normalized or "equivalence" in normalized:
        result.append("partition")
    if "decision" in normalized or "d\u00e9cision" in normalized:
        result.append("table_decision")
    return result or [technique]


def _cdata(value: Any) -> str:
    text = "" if value is None else str(value)
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _step_xml(number: int, action: str, expected: str) -> str:
    return ("      <step>\n"
            f"        <step_number>{number}</step_number>\n"
            f"        <actions>{_cdata(action)}</actions>\n"
            f"        <expectedresults>{_cdata(expected)}</expectedresults>\n"
            "        <execution_type>1</execution_type>\n"
            "      </step>")


def _request_description(case: dict[str, Any], body: str) -> str:
    method = _method(case)
    path = _path_for_export(case)
    body_display = _short_display(body)
    description = f"{method} {path}"
    if body_display:
        description += f"\nCorps : {body_display}"
    return description


def _steps(case: dict[str, Any], body: str) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    preconditions = str(case.get("preconditions") or "").strip()
    if preconditions:
        result.append((f"Pr\u00e9parer les pr\u00e9conditions : {preconditions}", "Les pr\u00e9conditions sont en place."))
    result.append((f"Envoyer la requ\u00eate HTTP : {_request_description(case, body)}", "La requ\u00eate est envoy\u00e9e au syst\u00e8me sous test."))
    if case.get("ambiguous"):
        note = str(case.get("ambiguity_note") or case.get("expected_result", ""))
        result.append(("Classer le cas A_ARBITRER : " + note, "A_ARBITRER ; verdict en attente d'arbitrage."))
    else:
        result.append((f"V\u00e9rifier le statut HTTP attendu : {case.get('expected_status')}", str(case.get("expected_result", ""))))
    return result


def _xml(cases_by_req: dict[str, list[dict[str, Any]]], sources: dict[str, str]) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<testsuite name="Petclinic - exigences">']
    for req_id in sorted(cases_by_req):
        lines.append(f"  <testsuite name={quoteattr(req_id)}>")
        for case in cases_by_req[req_id]:
            case_id = str(case["tc_id"])
            title = str(case.get("title", case.get("titre", "Cas de test")))
            technique = str(case.get("technique", ""))
            partition = str(case.get("partition", ""))
            name = f"{case_id} - {title}"
            summary = (f"Exigence source : {sources.get(req_id) or case.get('source_requirement', req_id)}\n"
                       f"Technique : {technique}\nPartition couverte : {partition}")
            if case.get("ambiguous"):
                summary += ("\nStatut : A_ARBITRER\nPoint a arbitrer : "
                            + str(case.get("ambiguity_note") or "Interpretation non tranchee par l'exigence."))
            preconditions = str(case.get("preconditions") or "")
            priority = IMPORTANCE.get(str(case.get("priority", "medium")).lower(), 2)
            body = _body_text(_body_for_export(case))
            steps = _steps(case, body)
            lines.extend([
                f"    <testcase name={quoteattr(name)}>",
                f"      <summary>{_cdata(summary)}</summary>",
                f"      <preconditions>{_cdata(preconditions)}</preconditions>",
                f"      <importance>{priority}</importance>",
                "      <execution_type>1</execution_type>",
                "      <steps>",
            ])
            lines.extend(_step_xml(index, action, expected) for index, (action, expected) in enumerate(steps, 1))
            lines.extend(["      </steps>", "      <keywords>", f"        <keyword name={quoteattr(req_id)}/>"])
            lines.extend(f"        <keyword name={quoteattr(keyword)}/>" for keyword in _technique_keywords(technique))
            lines.extend(["      </keywords>", "    </testcase>"])
        lines.append("  </testsuite>")
    lines.append("</testsuite>")
    return "\n".join(lines) + "\n"


def _csv_row(case: dict[str, Any]) -> dict[str, str]:
    body = _body_text(_body_for_export(case))
    return {
        "tc_id": str(case.get("tc_id", "")),
        "req_id": str(case.get("req_id", "")),
        "titre": str(case.get("title", case.get("titre", ""))),
        "technique": str(case.get("technique", "")),
        "partition": str(case.get("partition", "")),
        "valide": str(bool(case.get("valid", False))).lower(),
        "pr\u00e9conditions": str(case.get("preconditions", "")),
        "m\u00e9thode": _method(case),
        "chemin": _path_for_export(case),
        "corps mat\u00e9rialis\u00e9": body,
        "statut attendu": "" if case.get("expected_status") is None else str(case.get("expected_status", "")),
        "r\u00e9sultat attendu": str(case.get("expected_result", "")),
        "priorit\u00e9": str(case.get("priority", "")),
    }


def export_run(run_dir: str | Path, requirements: list[Requirement] | None = None,
               model: str = "unknown", delimiter: str = ",") -> dict[str, Any]:
    """Export retained validated cases to generic CSV and TestLink XML."""
    run_path = Path(run_dir)
    if len(delimiter) != 1:
        raise ValueError("Le separateur CSV doit etre un caractere unique.")
    case_file = next((run_path / name for name in CASE_FILES if (run_path / name).is_file()), None)
    if case_file is None:
        raise ExportError("Aucun fichier de cas retenus trouve (deduplicated.json, validated_cases.json ou cases.json).")
    payload = _load_json(case_file, [])
    cases = _unwrap_cases(payload)
    triage = _load_json(run_path / "triage.json", [])
    triage_rows = triage if isinstance(triage, list) else triage.get("results", [])
    non_testable = [row for row in triage_rows if row.get("testability") == "NON_TESTABLE"]
    non_testable_ids = {str(row.get("req_id", "")) for row in non_testable}
    source_map = {req.requirement_id: req.original_requirement for req in (requirements or [])}
    retained: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for case in cases:
        if not isinstance(case, dict):
            skipped.append({"tc_id": "<cas illisible>", "req_id": "", "reason": "Le cas n'est pas un objet JSON."})
            continue
        case_id, req_id = _case_id(case), str(case.get("req_id", ""))
        if req_id in non_testable_ids:
            skipped.append({"tc_id": case_id, "req_id": req_id, "reason": "Exigence NON_TESTABLE."})
            continue
        request = case.get("request") or {}
        body = _body_for_export(case)
        if isinstance(request, dict) and request.get("body_spec") and body is None:
            skipped.append({"tc_id": case_id, "req_id": req_id, "reason": "Le corps contient encore des specifications abstraites, sans valeurs materialisees."})
            continue
        required = ("tc_id", "req_id", "title", "technique", "partition", "request", "expected_status", "expected_result", "priority", "valid")
        missing = [field for field in required if field not in case]
        if missing:
            skipped.append({"tc_id": case_id, "req_id": req_id, "reason": "Champs manquants : " + ", ".join(missing)})
            continue
        retained.append(case)

    if isinstance(payload, dict):
        duplicate_groups = payload.get("duplicate_groups", payload.get("duplicates", []))
        for group in duplicate_groups if isinstance(duplicate_groups, list) else []:
            if not isinstance(group, dict):
                continue
            duplicates = group.get("duplicates", group.get("removed_cases", []))
            for duplicate in duplicates if isinstance(duplicates, list) else []:
                skipped.append({"tc_id": _case_id(duplicate), "req_id": str(duplicate.get("req_id", group.get("req_id", ""))),
                                "reason": f"Doublon supprime ; cas conserve : {group.get('kept_tc_id', group.get('kept', 'inconnu'))}."})

    rejected = _load_json(run_path / "rejected.json", [])
    if isinstance(rejected, dict):
        rejected = rejected.get("rejected", rejected.get("rejected_cases", rejected.get("cases", [])))
    for item in rejected if isinstance(rejected, list) else []:
        if isinstance(item, dict):
            raw_case = item.get("case", item)
            skipped.append({"tc_id": _case_id(raw_case), "req_id": str(raw_case.get("req_id", item.get("req_id", ""))),
                            "reason": str(item.get("reason", "Cas rejete par la validation."))})

    execution_results = _load_json(run_path / "execution_results.json", [])
    execution_status_by_id = {
        str(item.get("tc_id")): str(item.get("status"))
        for item in execution_results
        if isinstance(item, dict) and item.get("tc_id") is not None and item.get("status")
    } if isinstance(execution_results, list) else {}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_requirement: Counter[str] = Counter()
    execution_status_counts: Counter[str] = Counter()
    for case in retained:
        req_id = str(case["req_id"])
        grouped[req_id].append(case)
        by_requirement[req_id] += 1
        fallback_status = case.get("execution_status") or ("A_ARBITRER" if case.get("ambiguous") else "NON_EXECUTE")
        execution_status_counts[execution_status_by_id.get(str(case.get("tc_id")), fallback_status)] += 1
    csv_path = run_path / "testcases.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_COLUMNS, delimiter=delimiter, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(_csv_row(case) for case in retained)
    xml_path = run_path / "testlink.xml"
    xml_path.write_bytes(b"\xef\xbb\xbf" + _xml(grouped, source_map).encode("utf-8"))

    run_metadata = _load_json(run_path / "run.json", {})
    llm_metadata = run_metadata.get("llm", {}) if isinstance(run_metadata, dict) else {}
    exact_model = llm_metadata.get("model", run_metadata.get("model", model))
    report = {
        "run_id": run_path.name,
        "model": exact_model,
        "formats": {
            "csv_generic": {"path": csv_path.name, "case_count": len(retained), "by_requirement": dict(sorted(by_requirement.items()))},
            "testlink_xml": {"path": xml_path.name, "case_count": len(retained), "by_requirement": dict(sorted(by_requirement.items()))},
        },
        "ignored_cases": skipped,
        "non_testable_requirements": non_testable,
        "ambiguous_case_count": sum(bool(case.get("ambiguous")) for case in retained),
        "ambiguous_by_requirement": dict(sorted(Counter(str(case.get("req_id", "")) for case in retained if case.get("ambiguous")).items())),
        "execution_status_counts": dict(sorted(execution_status_counts.items())),
    }
    (run_path / "export_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
