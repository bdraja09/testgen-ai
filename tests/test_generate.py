import json
from pathlib import Path

import pytest

from testgen.endpoint_catalog import EndpointCatalog
from testgen.generate import generate_cases
from testgen.loader import load_requirements
from testgen.models import TriageResult


class FakeClient:
    model = "mock-qwen"
    run_metadata = {"backend": "mock", "model": "mock-qwen", "temperature": 0}

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.prompts = []

    def chat_json(self, prompt):
        self.prompts.append(prompt)
        output = self.outputs.pop(0)
        return output, json.dumps(output, ensure_ascii=False)


def _pc001_case(tc_id="TC-PC001-01", path="/owners", valid=True):
    first_name_length = 1 if valid else 0
    return {
        "tc_id": tc_id, "req_id": "PC-001", "title": "Prenom au minimum",
        "technique": "valeurs_limites_partitions", "partition": "longueur minimale valide" if valid else "longueur min-1",
        "preconditions": "", "request": {
            "method": "POST", "path": path, "path_params": {}, "headers": {}, "auth_profile": "anonymous",
            "body_spec": {
                "firstName": {"kind": "string", "length": first_name_length, "charset": "letters"},
                "lastName": {"kind": "string", "length": 8, "charset": "letters", "words": 1},
                "address": {"kind": "string", "length": 12, "charset": "letters"},
                "city": {"kind": "string", "length": 8, "charset": "letters"},
                "telephone": {"kind": "phone", "digits": 10},
            },
        },
        "expected_status": 201 if valid else 400,
        "expected_result": ("La requete n'est pas rejetee pour cause de longueur minimale. Statut HTTP 201 selon le contrat OpenAPI." if valid else "La valeur est plus courte que la longueur minimale de l'exigence. Statut HTTP 400 selon le contrat OpenAPI."),
        "priority": "high", "valid": valid, "steps": [],
    }


def _inputs(tmp_path, client):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Limites explicites.")]
    report = generate_cases(requirements, triage, EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"),
                           client, tmp_path, {"PC-001"})
    return report


def test_generation_validates_testcase_and_saves_raw_io(tmp_path):
    client = FakeClient([{"req_id": "PC-001", "batch_complete": True,
                          "cases": [_pc001_case(valid=True), _pc001_case("TC-PC001-02", valid=False)]}])
    report = _inputs(tmp_path, client)
    assert report["generated_case_count"] == 2
    assert report["llm_calls"] == 1 and report["retries"] == 0
    assert "/owners" in client.prompts[0]
    assert "/users" not in client.prompts[0]
    assert "min-1" in client.prompts[0]
    assert "Propri\u00e9taire" not in client.prompts[0]
    cases = json.loads((tmp_path / "generated.json").read_text(encoding="utf-8"))
    assert cases[0]["request"]["body_spec"]["firstName"]["length"] == 1
    assert (tmp_path / "raw/generate/PC-001/batch_01_attempt_1.prompt.txt").exists()
    assert (tmp_path / "raw/generate/PC-001/batch_01_attempt_1.response.txt").exists()
    assert json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["generation"]["retries"] == 0


def test_generation_accumulates_valid_batches_and_assigns_stable_ids(tmp_path):
    first = _pc001_case(tc_id="temporary-01", valid=True)
    second = _pc001_case(tc_id="temporary-01", valid=False)
    client = FakeClient([
        {"req_id": "PC-001", "batch_complete": False, "cases": [first]},
        {"req_id": "PC-001", "batch_complete": True, "cases": [second]},
    ])

    report = _inputs(tmp_path, client)

    assert report["generated_case_count"] == 2
    assert report["requirements"][0]["batches"] == 2
    assert report["llm_calls"] == 2
    cases = json.loads((tmp_path / "generated.json").read_text(encoding="utf-8"))
    assert [case["tc_id"] for case in cases] == ["TC-PC001-01", "TC-PC001-02"]
    assert "Lot 2 sur" in client.prompts[1]
    assert '"tc_id": "TC-PC001-01"' in client.prompts[1]


def test_generation_discards_partial_requirement_when_later_batch_fails(tmp_path):
    first = _pc001_case(tc_id="temporary-01", valid=True)
    invalid = _pc001_case(tc_id="temporary-02", path="/invented")
    client = FakeClient([
        {"req_id": "PC-001", "batch_complete": False, "cases": [first]},
        {"req_id": "PC-001", "batch_complete": True, "cases": [invalid]},
        {"req_id": "PC-001", "batch_complete": True, "cases": [invalid]},
        {"req_id": "PC-001", "batch_complete": True, "cases": [invalid]},
    ])

    report = _inputs(tmp_path, client)

    assert report["generated_case_count"] == 0
    assert report["requirements"][0]["status"] == "FAILED"
    assert report["requirements"][0]["batches"] == 1
    assert "endpoint/methode absents" in report["failures"][0]["reason"]


def test_invalid_endpoint_is_returned_to_model_for_one_retry(tmp_path):
    invalid = _pc001_case(path="/owners-not-in-openapi")
    corrected = _pc001_case()
    client = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [invalid]},
                         {"req_id": "PC-001", "batch_complete": True, "cases": [corrected]}])
    report = _inputs(tmp_path, client)
    assert report["generated_case_count"] == 1
    assert report["llm_calls"] == 2 and report["retries"] == 1
    assert "endpoint/methode absents du catalogue" in client.prompts[1]


def test_retries_twice_then_marks_requirement_failed(tmp_path):
    invalid = {"req_id": "PC-001", "batch_complete": True, "cases": [_pc001_case(path="/invented")]}
    client = FakeClient([invalid, invalid, invalid])
    report = _inputs(tmp_path, client)
    assert report["generated_case_count"] == 0
    assert report["llm_calls"] == 3 and report["retries"] == 2
    assert report["failures"][0]["req_id"] == "PC-001"
    assert "endpoint/methode absents" in report["failures"][0]["reason"]
    assert len(list((tmp_path / "raw/generate/PC-001").glob("batch_01_attempt_*.prompt.txt"))) == 3


def test_nested_required_openapi_field_is_available_for_valuespec():
    requirements = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    pc008 = requirements["PC-008"]
    entity, endpoints = catalog.for_requirement(pc008)
    assert entity == "pets"
    pet_post = catalog.find("POST", "/owners/{ownerId}/pets", entity)
    assert pet_post is not None
    assert "type" in pet_post["required_fields"]
    assert any(part.get("type") == "object" for part in pet_post["request_schema"]["properties"]["type"]["allOf"])


def test_nested_role_body_validates_leaf_path_and_oracle_source(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-016", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Role format.")]
    body = {
        "username": {"kind": "string", "length": 8, "charset": "letters"},
        "roles": {"kind": "array", "length": 1, "items": {"kind": "object", "fields": {
            "name": {"kind": "role", "length": 8}
        }}},
    }
    case = {
        "tc_id": "TC-PC016-01", "req_id": "PC-016", "title": "Role conforme",
        "technique": "valeurs_limites_partitions", "partition": "ROLE valide",
        "preconditions": "", "request": {"method": "POST", "path": "/users", "path_params": {},
        "headers": {}, "auth_profile": "anonymous", "body_spec": body},
        "expected_status": 201, "expected_result": "Le rôle respecte le format. Statut HTTP 201 selon le contrat OpenAPI.",
        "priority": "high", "valid": True, "steps": [],
    }
    case["expected_status"] = 200
    case["expected_result"] = "La requete n'est pas rejetee pour cause de format du role. Statut HTTP 200 selon le contrat OpenAPI."
    client = FakeClient([{"req_id": "PC-016", "batch_complete": True, "cases": [case]}])
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    report = generate_cases(requirements, triage, catalog, client, tmp_path, {"PC-016"})
    assert report["case_count_by_requirement"] == {"PC-016": 1}
    cases = json.loads((tmp_path / "generated.json").read_text(encoding="utf-8"))
    assert cases[0]["oracle_source"] == "openapi"
    assert "roles[0].name" in client.prompts[0]


def test_transport_failure_does_not_consume_validation_retry(tmp_path):
    from testgen.llm_client import LLMError

    class TransportFailClient(FakeClient):
        def chat_json(self, prompt):
            self.prompts.append(prompt)
            raise LLMError("HTTP 429")

    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Limites.")]
    client = TransportFailClient([])
    report = generate_cases(requirements, triage, EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"), client, tmp_path, {"PC-001"}, rate_limit_cooldowns=0)
    assert report["llm_calls"] == 1
    assert report["validation_retries"] == 0


def test_nested_invalid_leaf_is_counted_as_single_failure(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-016", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Role format.")]
    case = {
        "tc_id": "TC-PC016-02", "req_id": "PC-016", "title": "Role trop court",
        "technique": "valeurs_limites_partitions", "partition": "longueur sous la borne",
        "preconditions": "", "request": {"method": "POST", "path": "/users", "path_params": {},
        "headers": {}, "auth_profile": "anonymous", "body_spec": {
            "username": {"kind": "string", "length": 8, "charset": "letters"},
            "roles": {"kind": "array", "length": 1, "items": {"kind": "object", "fields": {
                "name": {"kind": "role", "length": 6}
            }}},
        }},
        "expected_status": 400, "expected_result": "Le format du role est invalide. Statut HTTP 400 selon le contrat OpenAPI.",
        "priority": "high", "valid": False, "steps": [],
    }
    client = FakeClient([{"req_id": "PC-016", "batch_complete": True, "cases": [case]}])
    report = generate_cases(requirements, triage, EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"), client, tmp_path, {"PC-016"})
    assert report["case_count_by_requirement"] == {"PC-016": 1}
    assert "roles[0].name" in client.prompts[0]


def test_phone_format_guidance_lists_required_partition_classes():
    from testgen.generate import derive_boundary_guidance

    requirement = next(item for item in load_requirements("data/exigences_petclinic_brouillon.csv") if item.requirement_id == "PC-005")
    guidance = " ".join(derive_boundary_guidance(requirement))
    for required_class in ("9", "10", "11", "lettres", "symboles", "espace au milieu", "espaces en debut", "espaces en fin", "chaine vide", "absent", "null"):
        assert required_class in guidance


def test_successful_requirement_is_skipped_unless_force_is_set(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Limits.")]
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    first = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [_pc001_case()]}])
    generate_cases(requirements, triage, catalog, first, tmp_path, {"PC-001"})
    second = FakeClient([])
    report = generate_cases(requirements, triage, catalog, second, tmp_path, {"PC-001"})
    assert second.prompts == []
    assert report["requirements"][0]["status"] == "SKIPPED_SUCCESS"
    assert report["case_count_by_requirement"] == {"PC-001": 1}

    forced = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [_pc001_case()]}])
    generate_cases(requirements, triage, catalog, forced, tmp_path, {"PC-001"}, force=True)
    assert len(forced.prompts) == 1


def test_requirement_word_count_is_invalid_on_nested_case_leaf(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    case = _pc001_case(valid=False)
    case["request"]["body_spec"]["firstName"] = {"kind": "string", "length": 20, "charset": "letters", "words": 4}
    case["expected_result"] = "Le prenom depasse la limite de trois mots. Statut HTTP 400 selon le contrat OpenAPI."
    client = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [case]}])
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Limits.")]
    report = generate_cases(requirements, triage, EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"), client, tmp_path, {"PC-001"})
    assert report["case_count_by_requirement"] == {"PC-001": 1}


def test_ambiguous_cases_are_a_arbitrer_and_reported_separately(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    case = _pc001_case(valid=True)
    case.update({"expected_status": None, "expected_result": "Arbitrer l'acceptation des espaces autour du nom.",
                 "oracle_source": "ambiguous", "ambiguous": True,
                 "ambiguity_note": "L'exigence ne precise pas les espaces en fin de valeur.",
                 "execution_status": "A_ARBITRER"})
    client = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [case]}])
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Format.")]
    report = generate_cases(requirements, triage, EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"), client, tmp_path, {"PC-001"})
    assert report["ambiguous_case_count"] == 1
    assert report["ambiguous_by_requirement"] == {"PC-001": 1}
    assert report["execution_status_counts"] == {"A_ARBITRER": 1}
    case_saved = json.loads((tmp_path / "generated.json").read_text(encoding="utf-8"))[0]
    assert case_saved["expected_status"] is None
    assert case_saved["oracle_source"] == "ambiguous"
    assert case_saved["execution_status"] == "A_ARBITRER"


def test_boundary_prompt_is_generic_and_does_not_read_reference_data():
    prompt = Path("prompts/boundary_partition.md").read_text(encoding="utf-8")
    assert "PC-001" not in prompt
    assert "reference/reference_cases.csv" not in prompt
    for phrase in ("ponctuation", "caracteres de controle", "separateur interdit", "espaces seuls", "A_ARBITRER", "maxima"):
        assert phrase in prompt
    assert 'Ne renvoie jamais auth_profile=null' in prompt
    assert "N'utilise pas kind=literal pour inventer les valeurs de remplissage" in prompt
    assert "termine chaque expected_result ordinaire par la mention exacte" in prompt


# --- Résilience : limites de débit, reprise partielle, expected_status omis -----------------------------------

def _generate(tmp_path, client, **kwargs):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(req_id="PC-001", testability="TESTABLE", technique="valeurs_limites_partitions", justification="Limites.")]
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    return generate_cases(requirements, triage, catalog, client, tmp_path, {"PC-001"}, **kwargs)


def test_rate_limit_waits_and_retries_the_same_batch(tmp_path):
    from testgen.llm_client import LLMError

    class RateLimitedOnce(FakeClient):
        def chat_json(self, prompt):
            self.prompts.append(prompt)
            if len(self.prompts) == 1:
                raise LLMError("HTTP 429 : limite de debit atteinte")
            output = self.outputs.pop(0)
            return output, json.dumps(output, ensure_ascii=False)

    client = RateLimitedOnce([{"req_id": "PC-001", "batch_complete": True, "cases": [_pc001_case()]}])
    report = _generate(tmp_path, client, cooldown_seconds=0)
    assert report["failures"] == []
    assert report["generated_case_count"] == 1
    assert report["llm_calls"] == 2 and report["validation_retries"] == 0


def test_failed_requirement_keeps_validated_batches_and_resumes(tmp_path):
    from testgen.llm_client import LLMError

    class FailsOnSecondBatch(FakeClient):
        def chat_json(self, prompt):
            self.prompts.append(prompt)
            if len(self.prompts) == 2:
                raise LLMError("HTTP 500 : erreur temporaire")
            output = self.outputs.pop(0)
            return output, json.dumps(output, ensure_ascii=False)

    first = FailsOnSecondBatch([{"req_id": "PC-001", "batch_complete": False, "cases": [_pc001_case(valid=True)]}])
    report = _generate(tmp_path, first, rate_limit_cooldowns=0)
    assert report["failures"][0]["partial_cases_kept"] == 1
    assert (tmp_path / "raw/generate/PC-001/partial_cases.json").is_file()
    assert report["generated_case_count"] == 0

    second = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [_pc001_case(valid=False)]}])
    report = _generate(tmp_path, second)
    assert report["failures"] == []
    assert report["llm_calls"] == 1  # le lot 1 n'est pas repayé
    assert report["generated_case_count"] == 2
    assert not (tmp_path / "raw/generate/PC-001/partial_cases.json").exists()
    assert "Lot 2" in second.prompts[0]


def test_ambiguous_case_may_omit_expected_status(tmp_path):
    case = _pc001_case(valid=True)
    case.update({"ambiguous": True, "ambiguity_note": "Le point doit etre arbitre.", "oracle_source": "ambiguous",
                 "execution_status": "A_ARBITRER", "expected_result": "Question a arbitrer : prenoms accentues acceptes ?"})
    del case["expected_status"]
    client = FakeClient([{"req_id": "PC-001", "batch_complete": True, "cases": [case]}])
    report = _generate(tmp_path, client)
    assert report["failures"] == []
    assert report["ambiguous_case_count"] == 1
