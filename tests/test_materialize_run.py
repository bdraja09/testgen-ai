import json

from testgen.materialize import materialize_run
from testgen.models import ValueSpec


def test_materialize_run_adds_body_and_omits_absent_fields(tmp_path):
    case = {
        "tc_id": "TC-PC001-01",
        "req_id": "PC-001",
        "request": {
            "method": "POST",
            "path": "/owners",
            "path_params": {},
            "body_spec": {
                "firstName": ValueSpec(kind="string", length=1, charset="letters").model_dump(mode="json"),
                "lastName": {"kind": "absent"},
                "city": {"kind": "null"},
            },
        },
    }
    (tmp_path / "deduplicated.json").write_text(json.dumps({"kept_cases": [case]}), encoding="utf-8")

    report = materialize_run(tmp_path)

    assert report["materialized_case_count"] == 1
    result = json.loads((tmp_path / "materialized_cases.json").read_text(encoding="utf-8"))[0]
    assert result["request"]["materialized_body"] == {"firstName": "a", "city": None}
