from __future__ import annotations
import json
import unicodedata
from pathlib import Path
from typing import Any
from .models import Requirement, TriageResult

TECHNIQUE_HINTS = {
    "valeurs limites + partitions": "valeurs_limites_partitions",
    "valeurs limites": "valeurs_limites_partitions",
    "valeurs limites (dates) + partitions": "valeurs_limites_partitions",
    "table de decision": "table_decision",
    "table de decision / partitions": "table_decision",
    "partitions": "partitions",
    "aucune": "aucune",
}


def _normalize_hint(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.strip().lower())
    return "".join(char for char in normalized if not unicodedata.combining(char)).split(":", 1)[0].strip()


def _prompt(template: str, requirement: Requirement, ignore_hint: bool) -> str:
    source = requirement.model_dump(exclude={"indice_technique_non_valide"}) if ignore_hint else requirement.model_dump()
    return template.replace("{requirement}", json.dumps(source, ensure_ascii=False, indent=2))

def run_triage(requirements: list[Requirement], client: Any, prompt_path: str | Path,
               run_dir: str | Path, ignore_hint: bool = False) -> list[TriageResult]:
    run_path = Path(run_dir)
    raw_dir = run_path / "raw" / "triage"
    raw_dir.mkdir(parents=True, exist_ok=True)
    template = Path(prompt_path).read_text(encoding="utf-8")
    results: list[TriageResult] = []
    raw_records: list[dict[str, Any]] = []
    for requirement in requirements:
        prompt = _prompt(template, requirement, ignore_hint)
        parsed, raw = client.chat_json(prompt)
        result = TriageResult.model_validate(parsed)
        if result.req_id != requirement.requirement_id:
            raise ValueError(f"Triage returned req_id {result.req_id} for {requirement.requirement_id}")
        hint = TECHNIQUE_HINTS.get(_normalize_hint(requirement.indice_technique_non_valide))
        result.hint_agreement = None if ignore_hint or hint is None else result.technique == hint
        (raw_dir / f"{requirement.requirement_id}.prompt.txt").write_text(prompt, encoding="utf-8")
        (raw_dir / f"{requirement.requirement_id}.response.txt").write_text(raw, encoding="utf-8")
        raw_records.append({"req_id": requirement.requirement_id, "prompt": prompt, "response": raw,
                           "model": getattr(client, "model", "unknown")})
        results.append(result)
    (run_path / "triage.json").write_text(json.dumps([item.model_dump() for item in results], ensure_ascii=False, indent=2), encoding="utf-8")
    metadata = getattr(client, "run_metadata", {"model": getattr(client, "model", "unknown")})
    (run_path / "run.json").write_text(json.dumps({"run_id": run_path.name, "llm": metadata}, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_path / "raw" / "triage" / "manifest.json").write_text(json.dumps(raw_records, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
