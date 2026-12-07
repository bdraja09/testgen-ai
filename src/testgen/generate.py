from __future__ import annotations

import json
import hashlib
import re
import time
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .endpoint_catalog import EndpointCatalog, EndpointCatalogError
from .llm_client import LLMError
from .models import Requirement, TestCase, TriageResult, ValueSpec


class GenerationResponse(BaseModel):
    req_id: str
    batch_complete: bool
    cases: list[TestCase]


class GenerationError(ValueError):
    """Raised for invalid generation inputs or an exhausted requirement."""


MAX_CASES_PER_BATCH = 5
MAX_GENERATION_BATCHES = 12


def _plain(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def derive_boundary_guidance(requirement: Requirement) -> list[str]:
    """Extract only numeric limits explicitly stated in the requirement text."""
    text = requirement.original_requirement
    guidance: list[str] = []
    ranges = re.findall(r"(\d+)\s+.\s*(\d+)\s*caract", text, re.IGNORECASE)
    for minimum, maximum in ranges:
        low, high = int(minimum), int(maximum)
        guidance.append(f"longueur {low}..{high}: tester {low-1}, {low}, {low+1}, {high-1}, {high}, {high+1}, plus une valeur nominale")
    words = re.search(r"d'un\s+.\s*(trois|\d+)\s+mots", text, re.IGNORECASE)
    if words:
        count = {"trois": 3}.get(words.group(1), int(words.group(1)) if words.group(1).isdigit() else 0)
        guidance.append(f"nombre de mots: 1..{count}; tester une valeur de chaque classe valide et invalide")
    exact_digits = re.search(r"exactement\s+(\d+)\s+chiffres", text, re.IGNORECASE)
    if exact_digits:
        count = int(exact_digits.group(1))
        guidance.append(f"format telephone: exactement {count} chiffres; tester {count-1}, {count}, {count+1}, lettres, symboles, espace au milieu, espaces en debut, espaces en fin, chaine vide, absent, null")
    if re.search(r"index de page.*commence.*\b0\b", text, re.IGNORECASE):
        guidance.append("index de page: minimum 0; aucun maximum n'est fourni")
    size = re.search(r"taille de page.*?entre\s+(\d+)\s+et\s+(\d+)", text, re.IGNORECASE)
    if size:
        low, high = map(int, size.groups())
        guidance.append(f"taille de page: {low}..{high}; tester {low-1}, {low}, {low+1}, {high-1}, {high}, {high+1}")
    years = re.search(r"plus de\s+(\d+)\s+ans", text, re.IGNORECASE)
    if years and re.search(r"date de naissance", text, re.IGNORECASE):
        count = int(years.group(1))
        guidance.append(f"date: aujourd'hui et aujourd'hui - {count} annees calendaires; tester demain, aujourd'hui, hier, -{count} ans et -{count} ans - 1 jour")
    role = re.search(r"ROLE_.*?1\s+.\s*(\d+)\s+majuscule", text, re.IGNORECASE)
    if role:
        tail_max = int(role.group(1))
        total_min, total_max = len("ROLE_") + 1 + 1, len("ROLE_") + 1 + tail_max
        guidance.append(f"role: longueur totale {total_min}..{total_max} (prefixe ROLE_, lettre initiale, puis 1..{tail_max} caracteres)")
    return guidance


def _schema_type(schema: dict[str, Any]) -> str | None:
    direct = schema.get("type")
    if isinstance(direct, str):
        return direct
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf", []), list) else []:
        if isinstance(part, dict):
            nested = _schema_type(part)
            if nested:
                return nested
    return None


def _top_properties(endpoint: dict[str, Any]) -> dict[str, dict[str, Any]]:
    schema = endpoint.get("request_schema", {})
    props = schema.get("properties", {}) if isinstance(schema, dict) else {}
    return props if isinstance(props, dict) else {}


def _schema_field_names(schema: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for name, prop in _properties(schema).items():
        names.add(name)
        names.update(_schema_field_names(prop))
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf"), list) else []:
        if isinstance(part, dict):
            names.update(_schema_field_names(part))
    if isinstance(schema.get("items"), dict):
        names.update(_schema_field_names(schema["items"]))
    return names


def _relevant_endpoints(requirement: Requirement, endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = set(re.findall(r"\b[A-Za-z][A-Za-z0-9_]*\.([A-Za-z][A-Za-z0-9_]*)", requirement.source_dans_le_depot))
    if not fields:
        return endpoints
    matching = []
    for endpoint in endpoints:
        schema_names = _schema_field_names(endpoint.get("request_schema", {}))
        parameter_names = {str(item.get("name", "")) for item in endpoint.get("parameters", []) if isinstance(item, dict)}
        if fields.intersection(schema_names | parameter_names):
            matching.append(endpoint)
    return matching or endpoints


def _properties(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result = dict(schema.get("properties", {})) if isinstance(schema.get("properties"), dict) else {}
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf"), list) else []:
        if isinstance(part, dict):
            result.update(_properties(part))
    return result


def _required(schema: dict[str, Any], props: dict[str, dict[str, Any]]) -> set[str]:
    result = {name for name, prop in props.items() if prop.get("required") is True}
    raw = schema.get("required", [])
    if isinstance(raw, list):
        result.update(str(item) for item in raw)
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf"), list) else []:
        if isinstance(part, dict):
            result.update(_required(part, _properties(part)))
    return result


def _is_valid_spec(spec: ValueSpec, schema: dict[str, Any], required: bool) -> bool:
    """Check ValueSpec-kind compatibility, leaving business-bound invalidity for the next check."""
    if spec.kind in {"absent", "null"}:
        return True
    schema_type = _schema_type(schema)
    if schema_type == "object":
        return spec.kind == "object"
    if schema_type == "array":
        return spec.kind == "array"
    if schema_type == "string":
        if schema.get("format") == "date":
            return spec.kind == "date"
        if "telephone" in str(schema.get("description", "")).lower():
            return spec.kind in {"phone", "string"}
        return spec.kind in {"string", "role", "literal", "phone", "date"}
    if schema_type in {"integer", "number", "boolean"}:
        return spec.kind in {"literal", "integer"}
    return spec.kind in {"string", "date", "phone", "role", "literal"}


def _is_invalid_spec(spec: ValueSpec, schema: dict[str, Any], required: bool) -> bool:
    if spec.kind == "absent":
        return required
    if spec.kind == "null":
        return not bool(schema.get("nullable", False))
    if spec.kind == "string":
        if schema.get("minLength") is not None and spec.length is not None and spec.length < schema["minLength"]:
            return True
        if schema.get("maxLength") is not None and spec.length is not None and spec.length > schema["maxLength"]:
            return True
        if "\\S" in str(schema.get("pattern", "")) and spec.charset == "only_spaces":
            return True
        if bool(spec.forbidden_char):
            return True
        pattern = str(schema.get("pattern", ""))
        if "ROLE_" in pattern:
            return spec.charset != "role_valid"
        return False
    if spec.kind == "phone":
        return spec.non_digit_char is not None or spec.digits != schema.get("minLength") or spec.digits != schema.get("maxLength")
    if spec.kind == "date":
        return spec.offset_days is not None and spec.offset_days > 0
    if spec.kind == "role" and spec.length is not None:
        if "ROLE_" in str(schema.get("pattern", "")):
            return spec.length < 7 or spec.length > 80
        return spec.length < schema.get("minLength", 0) or spec.length > schema.get("maxLength", 10**9)
    if spec.kind == "integer":
        return spec.minimum is not None and spec.minimum < int(schema.get("minimum", -10**20))
    return False


def _invalid_leaf_paths(spec: ValueSpec, schema: dict[str, Any], path: str, required: bool,
                        requirement: Requirement | None = None) -> list[str]:
    if spec.kind in {"object", "array"}:
        if _is_invalid_spec(spec, schema, required):
            return [path]
        if spec.kind == "object":
            props = _properties(schema)
            required_fields = _required(schema, props)
            provided = set(spec.fields or {})
            unknown = provided - set(props)
            if unknown:
                raise ValueError(f"{path}: champs hors schema OpenAPI: {', '.join(sorted(unknown))}")
            missing = required_fields - provided
            if missing:
                raise ValueError(f"{path}: ValueSpec manquantes pour champs obligatoires: {', '.join(sorted(missing))}")
            leaves: list[str] = []
            for name, child in (spec.fields or {}).items():
                leaves.extend(_invalid_leaf_paths(child, props[name], f"{path}.{name}", name in required_fields, requirement))
            return leaves
        item_schema = schema.get("items", {})
        min_items, max_items = schema.get("minItems"), schema.get("maxItems")
        if min_items is not None and spec.length is not None and spec.length < min_items:
            return [path + ".length"]
        if max_items is not None and spec.length is not None and spec.length > max_items:
            return [path + ".length"]
        if spec.length == 0:
            return []
        return _invalid_leaf_paths(spec.items, item_schema, path + "[0]", True, requirement) if spec.items else [path + "[0]"]
    if spec.kind == "date" and requirement is not None:
        years = re.search(r"plus de\s+(\d+)\s+ans", requirement.original_requirement, re.IGNORECASE)
        limit = int(years.group(1)) if years else None
        if (spec.offset_days or 0) > 0 or (spec.offset_years or 0) > 0:
            return [path]
        if limit is not None and ((spec.offset_years or 0) < -limit or
                                  ((spec.offset_years or 0) == -limit and (spec.offset_days or 0) < 0)):
            return [path]
        return []
    if spec.kind == "string" and "telephone" in str(schema.get("description", "")).lower():
        if spec.charset != "digits" or spec.forbidden_char is not None:
            return [path]
    if spec.kind == "string" and requirement is not None:
        words_rule = re.search(r"d'un\s+a\s+(trois|\d+)\s+mots", _plain(requirement.original_requirement))
        if words_rule:
            max_words = int(words_rule.group(1)) if words_rule.group(1).isdigit() else 3
            if spec.words is not None and spec.words > max_words:
                return [path]
            if spec.charset in {"digits", "mixed", "only_spaces"}:
                return [path]
    return [path] if _is_invalid_spec(spec, schema, required) else []


def _literal_is_requirement_backed(spec: ValueSpec, requirement: Requirement) -> bool:
    """Concrete literals must be stated verbatim in the source requirement."""
    if spec.kind == "literal":
        value = spec.value
        return value is not None and str(value) in requirement.original_requirement
    if spec.kind == "object":
        return all(_literal_is_requirement_backed(child, requirement) for child in (spec.fields or {}).values())
    if spec.kind == "array":
        return spec.items is not None and _literal_is_requirement_backed(spec.items, requirement)
    return True


def _validate_cases(response: Any, requirement: Requirement, triage: TriageResult,
                    catalog: EndpointCatalog, entity: str, endpoints: list[dict[str, Any]]) -> GenerationResponse:
    result = GenerationResponse.model_validate(response)
    if result.req_id != requirement.requirement_id:
        raise ValueError(f"req_id retourne {result.req_id}, attendu {requirement.requirement_id}")
    route_set = {(item["method"], item["path"]): item for item in endpoints}
    for case in result.cases:
        if case.req_id != requirement.requirement_id:
            raise ValueError(f"{case.tc_id}: req_id different de l'exigence demandee")
        if case.technique != triage.technique:
            raise ValueError(f"{case.tc_id}: technique differente du triage ({triage.technique})")
        route = route_set.get((case.request.method.upper(), case.request.path))
        if route is None:
            raise ValueError(f"{case.tc_id}: endpoint/methode absents du catalogue {entity}: {case.request.method} {case.request.path}")
        properties = _top_properties(route)
        required_fields = set(route.get("required_fields", []))
        body_fields = set(case.request.body_spec)
        unknown = body_fields - set(properties)
        if unknown:
            raise ValueError(f"{case.tc_id}: champs hors schema OpenAPI: {', '.join(sorted(unknown))}")
        missing = required_fields - body_fields
        if missing:
            raise ValueError(f"{case.tc_id}: ValueSpec manquantes pour champs obligatoires: {', '.join(sorted(missing))}")
        focus_field = "birthDate" if re.search(r"date de naissance", requirement.original_requirement, re.IGNORECASE) else (
            "roles" if re.search(r"Role\.name", requirement.source_dans_le_depot, re.IGNORECASE) else None)
        if focus_field and focus_field not in body_fields:
            raise ValueError(f"{case.tc_id}: champ cible de l'exigence absent du body_spec: {focus_field}")
        invalid_fields: list[str] = []
        for name, spec in case.request.body_spec.items():
            prop = properties.get(name, {})
            is_required = name in required_fields
            if not _literal_is_requirement_backed(spec, requirement):
                raise ValueError(f"{case.tc_id}: literal non explicit dans l'exigence pour {name}; utilisez une ValueSpec abstraite")
            if not _is_valid_spec(spec, prop, is_required) and spec.kind not in {"absent", "null"}:
                raise ValueError(f"{case.tc_id}: ValueSpec de {name} incompatible avec son schema OpenAPI")
            invalid_fields.extend(_invalid_leaf_paths(spec, prop, name, is_required, requirement))
        if not case.ambiguous and case.valid and invalid_fields:
            raise ValueError(f"{case.tc_id}: cas valide avec champ(s) invalide(s): {', '.join(invalid_fields)}")
        if not case.ambiguous and not case.valid and len(invalid_fields) != 1:
            raise ValueError(f"{case.tc_id}: un seul champ doit etre invalide, detecte(s): {', '.join(invalid_fields) or 'aucun'}")
        if case.ambiguous:
            if not case.ambiguity_note or len(case.ambiguity_note) > 240:
                raise ValueError(f"{case.tc_id}: ambiguity_note doit etre courte et non vide")
            if case.expected_status is not None or case.oracle_source != "ambiguous" or case.execution_status != "A_ARBITRER":
                raise ValueError(f"{case.tc_id}: cas ambigu exige expected_status=null, oracle_source=ambiguous et execution_status=A_ARBITRER")
        else:
            if case.expected_status is None:
                raise ValueError(f"{case.tc_id}: expected_status ne peut etre null que pour un cas ambigu")
            if case.ambiguity_note is not None or case.oracle_source == "ambiguous":
                raise ValueError(f"{case.tc_id}: marqueurs d'ambiguite presents sur un cas ordinaire")
            if case.execution_status is not None:
                raise ValueError(f"{case.tc_id}: execution_status doit rester null avant execution")
            allowed_statuses = set(route.get("responses", {}))
            if str(case.expected_status) not in allowed_statuses:
                raise ValueError(f"{case.tc_id}: statut {case.expected_status} absent des reponses OpenAPI {sorted(allowed_statuses)}")
            if case.valid and not 200 <= case.expected_status < 300:
                raise ValueError(f"{case.tc_id}: cas valide avec statut non-success {case.expected_status}")
            if not case.valid and not 400 <= case.expected_status < 500:
                raise ValueError(f"{case.tc_id}: cas invalide avec statut hors 4xx {case.expected_status}")
        if not case.partition.strip():
            raise ValueError(f"{case.tc_id}: partition vide")
        if not case.ambiguous:
            source_has_status = re.search(rf"\b{case.expected_status}\b", requirement.original_requirement) is not None
            expected_source = "requirement" if source_has_status else "openapi"
            if case.oracle_source not in (None, expected_source):
                raise ValueError(f"{case.tc_id}: oracle_source doit valoir {expected_source}")
            case.oracle_source = expected_source
            if not source_has_status and not re.search(r"openapi|contrat", case.expected_result, re.IGNORECASE):
                raise ValueError(f"{case.tc_id}: expected_result doit preciser que le statut {case.expected_status} vient du contrat OpenAPI (oracle_source=openapi)")
            if case.valid and "la requete n'est pas rejetee pour cause de" not in _plain(case.expected_result):
                raise ValueError(f"{case.tc_id}: un cas valide doit exprimer la non-rejection pour la regle testee")
            if re.search(r"(proprietaire|animal|visite|role|compte).{0,35}(cree|enregistr|ajout|sauvegard|persist|successfully created)", _plain(case.expected_result), re.IGNORECASE):
                raise ValueError(f"{case.tc_id}: expected_result affirme un effet metier absent de l'exigence")
        else:
            case.execution_status = "A_ARBITRER"
    return result


def _request_prompt(template: str, requirement: Requirement, triage: TriageResult,
                    entity: str, endpoints: list[dict[str, Any]], retry_error: str,
                    batch_number: int, previous_cases: list[TestCase]) -> str:
    payload = {
        "requirement_id": requirement.requirement_id,
        "original_requirement": requirement.original_requirement,
        "source_in_repository": requirement.source_dans_le_depot,
        "stratum": requirement.strate,
    }
    values = {
        "requirement_json": json.dumps(payload, ensure_ascii=False, indent=2),
        "technique": triage.technique,
        "boundary_guidance": "\n".join(derive_boundary_guidance(requirement)) or "Aucune borne numerique explicite extraite.",
        "endpoint_catalog_json": json.dumps({"entity": entity, "endpoints": endpoints}, ensure_ascii=False, indent=2),
        "retry_error": retry_error or "Aucune.",
        "batch_context": (
            f"Lot {batch_number} sur {MAX_GENERATION_BATCHES}, maximum {MAX_CASES_PER_BATCH} nouveaux cas. "
            "Continue la couverture sans répéter les cas déjà produits. batch_complete=true uniquement "
            "si toutes les classes, bornes et ambiguïtés demandées dans le prompt sont couvertes; sinon "
            "renvoie des cas supplémentaires et batch_complete=false.\n"
            "Cas déjà produits : "
            + json.dumps(
                [{"tc_id": case.tc_id, "title": case.title, "partition": case.partition,
                  "valid": case.valid} for case in previous_cases],
                ensure_ascii=False,
            )
        ),
    }
    prompt = template
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", value)
    return prompt


def generate_cases(requirements: list[Requirement], triage_results: list[TriageResult],
                   catalog: EndpointCatalog, client: Any, run_dir: str | Path,
                   only: set[str] | None = None, prompt_path: str | Path = "prompts/boundary_partition.md",
                   max_validation_retries: int = 2, force: bool = False,
                   rate_limit_cooldowns: int = 2, cooldown_seconds: float = 65.0) -> dict[str, Any]:
    """Generate and Pydantic-validate cases, recording every prompt and raw model reply."""
    run_path = Path(run_dir)
    if hasattr(client, "set_run_id"):
        client.set_run_id(run_path.name)
    raw_root = run_path / "raw" / "generate"
    raw_root.mkdir(parents=True, exist_ok=True)
    requirement_map = {item.requirement_id: item for item in requirements}
    triage_map = {item.req_id: item for item in triage_results}
    selected = sorted(only if only is not None else {key for key, value in triage_map.items() if value.testability == "TESTABLE"})
    unknown = set(selected) - set(requirement_map)
    if unknown:
        raise GenerationError("Exigences inconnues: " + ", ".join(sorted(unknown)))
    missing_triage = set(selected) - set(triage_map)
    if missing_triage:
        raise GenerationError("Triage absent pour: " + ", ".join(sorted(missing_triage)))
    template = Path(prompt_path).read_text(encoding="utf-8")
    previous_report_path = run_path / "generate_report.json"
    previous_report = json.loads(previous_report_path.read_text(encoding="utf-8")) if previous_report_path.is_file() else {}
    triage_file = run_path / "triage.json"
    triage_hash = hashlib.sha256(triage_file.read_bytes()).hexdigest() if triage_file.is_file() else None
    same_triage = previous_report.get("triage_sha256") == triage_hash
    previous_successes = ({item.get("req_id") for item in previous_report.get("requirements", [])
                           if item.get("status") == "SUCCESS"} if same_triage else set())
    previous_cases_path = run_path / "generated.json"
    previous_cases = json.loads(previous_cases_path.read_text(encoding="utf-8")) if previous_cases_path.is_file() else []
    all_cases: list[TestCase] = []
    if not force:
        all_cases = [TestCase.model_validate(case) for case in previous_cases
                     if case.get("req_id") in previous_successes]
    failures: list[dict[str, str]] = []
    requirement_results: list[dict[str, Any]] = []
    llm_calls = total_retries = 0
    skipped_successes: list[str] = []

    for req_id in selected:
        if req_id in previous_successes and not force:
            skipped_successes.append(req_id)
            requirement_results.append({"req_id": req_id, "status": "SKIPPED_SUCCESS", "reason": "Generation deja reussie dans ce run; utiliser --force pour regenerer."})
            continue
        requirement, triage = requirement_map[req_id], triage_map[req_id]
        if triage.testability != "TESTABLE":
            requirement_results.append({"req_id": req_id, "status": "SKIPPED", "reason": "Exigence NON_TESTABLE."})
            continue
        entity, endpoints = catalog.for_requirement(requirement)
        endpoints = _relevant_endpoints(requirement, endpoints)
        req_raw_dir = raw_root / req_id
        req_raw_dir.mkdir(parents=True, exist_ok=True)
        final_error = ""
        succeeded = False
        calls = 0
        retries = 0
        batch_cases: list[TestCase] = []
        batch_count = 0
        batch_signatures: set[str] = set()
        partial_path = req_raw_dir / "partial_cases.json"
        if partial_path.is_file() and not force:
            # Resume: batches already validated in a previous (interrupted) run are kept, not paid for twice.
            partial = json.loads(partial_path.read_text(encoding="utf-8"))
            batch_cases = [TestCase.model_validate(item) for item in partial.get("cases", [])]
            batch_count = int(partial.get("batch_count", 0))
            batch_signatures = {json.dumps(case.model_dump(mode="json", exclude={"tc_id"}),
                                           ensure_ascii=False, sort_keys=True) for case in batch_cases}
        elif partial_path.is_file():
            partial_path.unlink()
        rate_limit_waits = 0
        while batch_count < MAX_GENERATION_BATCHES:
            batch_number = batch_count + 1
            retry_error = ""
            batch_succeeded = False
            for attempt in range(max_validation_retries + 1):
                if attempt:
                    retries += 1
                prompt = _request_prompt(template, requirement, triage, entity, endpoints,
                                         retry_error, batch_number, batch_cases)
                attempt_prefix = f"batch_{batch_number:02d}_attempt_{attempt + 1}"
                (req_raw_dir / f"{attempt_prefix}.prompt.txt").write_text(prompt, encoding="utf-8")
                llm_calls += 1
                calls += 1
                try:
                    cooldowns_used = 0
                    while True:
                        try:
                            parsed, raw = client.chat_json(prompt)
                            break
                        except LLMError as exc:
                            # Provider rate limit: wait for the quota window to reopen and retry the SAME batch,
                            # instead of abandoning the requirement and burning the remaining ones.
                            if "429" in str(exc) and cooldowns_used < rate_limit_cooldowns:
                                cooldowns_used += 1
                                rate_limit_waits += 1
                                time.sleep(cooldown_seconds)
                                llm_calls += 1
                                calls += 1
                                continue
                            raise
                    (req_raw_dir / f"{attempt_prefix}.response.txt").write_text(raw, encoding="utf-8")
                    validated = _validate_cases(parsed, requirement, triage, catalog, entity, endpoints)
                    if len(validated.cases) > MAX_CASES_PER_BATCH:
                        raise ValueError(f"Un lot ne peut pas contenir plus de {MAX_CASES_PER_BATCH} cas")
                    if not validated.cases and not validated.batch_complete:
                        raise ValueError("Un lot vide doit indiquer batch_complete=true")
                    if not validated.cases and not batch_cases:
                        raise ValueError("La génération ne contient aucun cas")
                    new_signatures = [
                        json.dumps(case.model_dump(mode="json", exclude={"tc_id"}),
                                   ensure_ascii=False, sort_keys=True)
                        for case in validated.cases
                    ]
                    if len(new_signatures) != len(set(new_signatures)) or batch_signatures.intersection(new_signatures):
                        raise ValueError("Le lot répète un cas déjà généré")
                    for signature, case in zip(new_signatures, validated.cases):
                        batch_signatures.add(signature)
                        case.tc_id = f"TC-{req_id.replace('-', '')}-{len(batch_cases) + 1:02d}"
                        batch_cases.append(case)
                    batch_succeeded = True
                    batch_count += 1
                    if validated.batch_complete:
                        succeeded = True
                        break
                    break
                except (ValidationError, ValueError, TypeError) as exc:
                    final_error = str(exc)
                    retry_error = final_error
                    (req_raw_dir / f"{attempt_prefix}.validation_error.txt").write_text(final_error, encoding="utf-8")
                except LLMError as exc:
                    final_error = f"Erreur transport LLM: {exc}"
                    (req_raw_dir / f"{attempt_prefix}.response.txt").write_text(final_error, encoding="utf-8")
                    break
                except Exception as exc:
                    final_error = f"Erreur LLM: {type(exc).__name__}: {exc}"
                    (req_raw_dir / f"{attempt_prefix}.response.txt").write_text(final_error, encoding="utf-8")
                    break
            if not batch_succeeded or succeeded:
                break
        if not succeeded and not final_error:
            final_error = f"La génération n'a pas signalé la fin après {MAX_GENERATION_BATCHES} lots."
        total_retries += retries
        if succeeded:
            if partial_path.is_file():
                partial_path.unlink()
            all_cases.extend(batch_cases)
            requirement_results.append({"req_id": req_id, "status": "SUCCESS", "entity": entity,
                                        "case_count": len(batch_cases), "batches": batch_count,
                                        "llm_calls": calls, "retries": retries})
        else:
            if batch_cases:
                partial_path.write_text(json.dumps({"batch_count": batch_count,
                                                    "cases": [case.model_dump(mode="json") for case in batch_cases]},
                                                   ensure_ascii=False, indent=2), encoding="utf-8")
            failure = {"req_id": req_id, "reason": final_error, "llm_calls": calls,
                       "batches": batch_count, "retries": retries, "partial_cases_kept": len(batch_cases),
                       "rate_limit_waits": rate_limit_waits}
            failures.append(failure)
            requirement_results.append({"req_id": req_id, "status": "FAILED", "entity": entity, **failure})

    cases_path = run_path / "generated.json"
    cases_path.write_text(json.dumps([case.model_dump(mode="json") for case in all_cases], ensure_ascii=False, indent=2), encoding="utf-8")
    failures_path = run_path / "generation_failures.json"
    failures_path.write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8")
    run_metadata_path = run_path / "run.json"
    metadata = json.loads(run_metadata_path.read_text(encoding="utf-8")) if run_metadata_path.is_file() else {}
    metadata.setdefault("run_id", run_path.name)
    metadata["llm"] = getattr(client, "run_metadata", metadata.get("llm", {"model": getattr(client, "model", "unknown")}))
    metadata["generation"] = {"model": metadata["llm"].get("model", "unknown"),
                               "llm_calls": llm_calls, "retries": total_retries,
                               "validation_retries": total_retries,
                               "max_validation_retries": max_validation_retries,
                               "triage_file": str(triage_file),
                               "triage_sha256": triage_hash}
    run_metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    oracle_review = []
    for case in all_cases:
        if case.ambiguous:
            continue
        source = requirement_map[case.req_id].original_requirement
        if case.expected_status is not None and not re.search(rf"\b{case.expected_status}\b", source):
            oracle_review.append({"tc_id": case.tc_id, "req_id": case.req_id,
                                  "reason": "Le statut HTTP attendu n'est pas explicite dans le texte de l'exigence; il a ete choisi parmi les reponses documentees dans OpenAPI et doit etre confirme."})
    client_metrics = getattr(client, "metrics", {})
    observed_counts = Counter(case.req_id for case in all_cases)
    case_counts = {req_id: observed_counts.get(req_id, 0) for req_id in sorted(set(selected) | set(observed_counts))}
    ambiguous_cases = [{"tc_id": case.tc_id, "req_id": case.req_id,
                        "ambiguity_note": case.ambiguity_note, "execution_status": "A_ARBITRER"}
                       for case in all_cases if case.ambiguous]
    ambiguous_counts = Counter(case.req_id for case in all_cases if case.ambiguous)
    execution_status_counts = Counter("A_ARBITRER" if case.ambiguous else "NON_EXECUTE" for case in all_cases)
    report = {"run_id": run_path.name, "model": metadata["llm"].get("model", "unknown"),
              "llm_calls": llm_calls, "retries": total_retries, "generated_case_count": len(all_cases),
              "validation_retries": total_retries, "rate_limited_count": client_metrics.get("rate_limited_count", 0),
              "transport_retries": client_metrics.get("transport_retries", 0),
              "request_count": client_metrics.get("request_count", llm_calls),
              "cumulative_wait_seconds": client_metrics.get("wait_seconds", 0),
              "tokens_consumed": client_metrics.get("tokens", {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}),
              "daily_ledger_path": client_metrics.get("daily_ledger_path"),
              "daily_requests_used": client_metrics.get("daily_requests"),
              "daily_tokens_used": client_metrics.get("daily_tokens"),
              "daily_requests_remaining": client_metrics.get("remaining_daily_requests"),
              "daily_tokens_remaining": client_metrics.get("remaining_daily_tokens"),
              "triage_file": str(triage_file), "triage_sha256": triage_hash,
              "case_count_by_requirement": case_counts,
              "ambiguous_case_count": len(ambiguous_cases),
              "ambiguous_by_requirement": {req_id: ambiguous_counts.get(req_id, 0) for req_id in case_counts},
              "ambiguous_cases": ambiguous_cases,
              "execution_status_counts": dict(execution_status_counts),
              "skipped_successes": skipped_successes,
              "failures": failures, "requirements": requirement_results, "oracle_review": oracle_review}
    (run_path / "generate_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
