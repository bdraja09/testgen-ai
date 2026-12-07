import json

import pytest
import requests

from testgen.endpoint_catalog import EndpointCatalog
from testgen.execution import execute_run


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.headers = {}
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("No JSON body.")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _case(tc_id, *, method="POST", path="/owners", auth_profile="anonymous", ambiguous=False):
    return {
        "tc_id": tc_id,
        "req_id": "PC-005",
        "preconditions": "Aucune",
        "ambiguous": ambiguous,
        "expected_status": None if ambiguous else (201 if method == "POST" else 200),
        "request": {
            "method": method,
            "path": path,
            "path_params": {},
            "body_spec": {"telephone": {"kind": "phone", "digits": 10}} if method == "POST" else {},
            "materialized_body": {"telephone": "0123456789"} if method == "POST" else {},
            "headers": {},
            "auth_profile": auth_profile,
        },
    }


def test_execute_run_passes_and_cleans_up_created_owner(tmp_path):
    cases = [_case("TC-PC005-01"), _case("TC-PC005-02", method="GET", path="/owners")]
    (tmp_path / "materialized_cases.json").write_text(json.dumps(cases), encoding="utf-8")
    session = FakeSession([FakeResponse(201, {"id": 42}), FakeResponse(200), FakeResponse(200)])
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")

    report = execute_run(tmp_path, "http://localhost:9966/petclinic/api", catalog, session=session)

    assert report["status_counts"] == {"PASS": 2}
    assert report["results"][0]["cleanup_status"] == "PASS"
    assert [call[0] for call in session.calls] == ["POST", "DELETE", "GET"]
    assert session.calls[1][1].endswith("/owners/42")


def test_execute_run_skips_auth_and_arbitrates_ambiguous_cases(tmp_path):
    cases = [
        _case("TC-PC005-01", auth_profile="OWNER_ADMIN"),
        _case("TC-PC005-02", ambiguous=True),
    ]
    (tmp_path / "materialized_cases.json").write_text(json.dumps(cases), encoding="utf-8")
    report = execute_run(
        tmp_path, "http://localhost:9966/petclinic/api",
        EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml"),
        session=FakeSession([]),
    )
    assert report["status_counts"] == {"A_ARBITRER": 1, "SKIPPED": 1}


def test_execute_run_marks_connection_errors_and_rejects_non_local_target(tmp_path):
    (tmp_path / "materialized_cases.json").write_text(
        json.dumps([_case("TC-PC005-01", method="GET", path="/owners")]), encoding="utf-8"
    )
    catalog = EndpointCatalog("../spring-petclinic-rest/src/main/resources/openapi.yml")
    report = execute_run(
        tmp_path, "http://localhost:9966/petclinic/api", catalog,
        session=FakeSession([requests.ConnectionError("offline")]),
    )
    assert report["status_counts"] == {"ERROR": 1}
    with pytest.raises(ValueError, match="uniquement un SUT HTTP"):
        execute_run(tmp_path, "https://example.com/api", catalog, session=FakeSession([]))
