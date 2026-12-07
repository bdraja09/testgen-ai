import csv
import json

from testgen.metrics import compare_metrics, compute_metrics


def _case(length):
    return {
        "tc_id": f"TC-PC001-{length:02d}",
        "req_id": "PC-001",
        "valid": True,
        "request": {
            "body_spec": {
                "firstName": {"kind": "string", "length": length, "charset": "letters"},
            },
        },
    }


def test_metrics_calculate_acceptance_reference_recall_and_nonredundancy(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "validation_report.json").write_text(json.dumps({
        "submitted_case_count": 2, "accepted_case_count": 1,
    }), encoding="utf-8")
    (run_dir / "validated_cases.json").write_text(json.dumps([_case(1)]), encoding="utf-8")
    (run_dir / "deduplicated.json").write_text(json.dumps({
        "kept_cases": [_case(1)],
    }), encoding="utf-8")
    reference_path = tmp_path / "reference_cases.csv"
    with reference_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            "ref_id", "req_id", "target_field", "partition_key", "expected_valid",
            "kind", "length", "charset",
        ])
        writer.writeheader()
        writer.writerow({
            "ref_id": "MIN", "req_id": "PC-001", "target_field": "firstName",
            "partition_key": "length_min", "expected_valid": "true",
            "kind": "string", "length": 1, "charset": "letters",
        })
        writer.writerow({
            "ref_id": "MAX", "req_id": "PC-001", "target_field": "firstName",
            "partition_key": "length_max", "expected_valid": "true",
            "kind": "string", "length": 30, "charset": "letters",
        })

    report = compute_metrics(run_dir, reference_path)

    assert report["quality"]["acceptance_rate"] == 0.5
    assert report["completeness"]["recall"] == 0.5
    assert report["completeness"]["unmatched_ref_ids"] == ["MAX"]
    assert report["non_redundancy"]["rate"] == 1.0
    comparison = compare_metrics(run_dir, run_dir)
    assert comparison["metrics"]["completeness"]["delta"] == 0


def test_project_reference_cases_cover_four_requirements():
    from testgen.metrics import _read_references

    rows = _read_references("reference/reference_cases.csv")
    assert len(rows) == 33
    assert {row["req_id"] for row in rows} == {"PC-001", "PC-005", "PC-008", "PC-010"}


def test_reference_expected_validity_matches_source_and_openapi():
    from testgen.endpoint_catalog import EndpointCatalog
    from testgen.generate import _invalid_leaf_paths, _relevant_endpoints, _top_properties
    from testgen.loader import load_requirements
    from testgen.metrics import _read_references
    from testgen.models import ValueSpec

    requirements = {
        item.requirement_id: item
        for item in load_requirements("data/exigences_petclinic_brouillon.csv")
    }
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    for row in _read_references("reference/reference_cases.csv"):
        requirement = requirements[row["req_id"]]
        entity, endpoints = catalog.for_requirement(requirement)
        endpoints = _relevant_endpoints(requirement, endpoints)
        field = row["target_field"].split(".", 1)[0].split("[", 1)[0]
        endpoint = next(item for item in endpoints if field in _top_properties(item))
        property_schema = _top_properties(endpoint)[field]
        required = field in set(endpoint.get("required_fields", []))
        invalid_paths = _invalid_leaf_paths(
            ValueSpec.model_validate(row["spec"]),
            property_schema,
            row["target_field"],
            required,
            requirement,
        )
        assert bool(invalid_paths) is not row["expected_valid"], row["ref_id"]
