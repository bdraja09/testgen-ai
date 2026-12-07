import json

from testgen.endpoint_catalog import EndpointCatalog
from testgen.loader import load_requirements
from testgen.models import TriageResult
from testgen.validation import validate_run


def _case(tc_id, path="/owners"):
    return {
        "tc_id": tc_id,
        "req_id": "PC-001",
        "title": "Prenom de longueur minimale",
        "technique": "valeurs_limites_partitions",
        "partition": "longueur_min",
        "preconditions": "",
        "request": {
            "method": "POST",
            "path": path,
            "path_params": {},
            "body_spec": {
                "firstName": {"kind": "string", "length": 1, "charset": "letters"},
                "lastName": {"kind": "string", "length": 6, "charset": "letters"},
                "address": {"kind": "string", "length": 10, "charset": "letters"},
                "city": {"kind": "string", "length": 5, "charset": "letters"},
                "telephone": {"kind": "phone", "digits": 10},
            },
            "headers": {},
            "auth_profile": "anonymous",
        },
        "expected_status": 201,
        "expected_result": "La requete n'est pas rejetee pour cause de longueur minimale. Statut HTTP 201 selon le contrat OpenAPI.",
        "priority": "high",
        "valid": True,
        "steps": [],
    }


def test_validate_run_separates_accepted_cases_and_rejections(tmp_path):
    (tmp_path / "generated.json").write_text(
        json.dumps([_case("TC-PC001-01"), _case("TC-PC001-02", "/not-in-openapi")]),
        encoding="utf-8",
    )
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    triage = [TriageResult(
        req_id="PC-001", testability="TESTABLE",
        technique="valeurs_limites_partitions", justification="Bornes explicites.",
    )]

    report = validate_run(
        requirements, triage,
        EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"),
        tmp_path,
    )

    assert report["submitted_case_count"] == 2
    assert report["accepted_case_count"] == 1
    assert report["rejected_case_count"] == 1
    accepted = json.loads((tmp_path / "validated_cases.json").read_text(encoding="utf-8"))
    rejected = json.loads((tmp_path / "rejected.json").read_text(encoding="utf-8"))
    assert accepted[0]["oracle_source"] == "openapi"
    assert rejected[0]["tc_id"] == "TC-PC001-02"
    assert "endpoint/methode absents" in rejected[0]["reason"]
