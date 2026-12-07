import json

from testgen.deduplication import deduplicate_run
from testgen.loader import load_requirements


def _case(tc_id, title, first_name_length=1, last_name_length=6):
    return {
        "tc_id": tc_id,
        "req_id": "PC-001",
        "title": title,
        "technique": "valeurs_limites_partitions",
        "partition": "longueur minimale",
        "request": {
            "method": "POST",
            "path": "/owners",
            "path_params": {},
            "body_spec": {
                "firstName": {"kind": "string", "length": first_name_length, "charset": "letters"},
                "lastName": {"kind": "string", "length": last_name_length, "charset": "letters"},
            },
            "headers": {},
        },
        "expected_status": 201,
        "expected_result": "La requete n'est pas rejetee pour cause de longueur minimale.",
        "valid": True,
        "ambiguous": False,
    }


def test_deduplicate_run_reports_exact_similar_and_retained_cases(tmp_path):
    cases = [
        _case("TC-PC001-01", "Prenom au minimum"),
        _case("TC-PC001-02", "Autre titre exact"),
        _case("TC-PC001-03", "Prenom au minimum", last_name_length=7),
        _case("TC-PC001-04", "Prenom trop long", first_name_length=30),
    ]
    (tmp_path / "validated_cases.json").write_text(json.dumps(cases), encoding="utf-8")
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")

    report = deduplicate_run(tmp_path, requirements, similarity_threshold=0.9)

    assert report["before_count"] == 4
    assert report["after_count"] == 2
    assert report["removed_exact_count"] == 1
    assert report["removed_similar_count"] == 1
    result = json.loads((tmp_path / "deduplicated.json").read_text(encoding="utf-8"))
    assert [case["tc_id"] for case in result["kept_cases"]] == ["TC-PC001-01", "TC-PC001-04"]
