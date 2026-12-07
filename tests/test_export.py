import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from testgen.export import CSV_COLUMNS, export_run
from testgen.models import Requirement


def _case(tc_id, req_id, title, body=None, preconditions=""):
    request = {"method": "POST", "path": "/owners", "path_params": {}}
    if body is not None:
        request["materialized_body"] = body
    return {
        "tc_id": tc_id, "req_id": req_id, "title": title,
        "technique": "valeurs_limites_partitions", "partition": "longueur=1 (& < >)",
        "preconditions": preconditions, "request": request,
        "expected_status": 201, "expected_result": "Propri\u00e9taire cr\u00e9\u00e9 : nom contenant ]]> et &.",
        "priority": "high", "valid": True,
    }


def test_csv_and_testlink_xml_exports(tmp_path):
    cases = [
        _case("TC-PC001-01", "PC-001", "Nom de Zo\u00e9 & <Martin>", {"firstName": "Zo\u00e9 & <Martin>"}, "Le catalogue existe."),
        _case("TC-PC002-01", "PC-002", "Nom avec apostrophe", {"lastName": "O'Neil"}),
        _case("TC-PC019-01", "PC-019", "Ne doit pas etre exporte", {"message": "vague"}),
    ]
    (tmp_path / "deduplicated.json").write_text(json.dumps({"kept_cases": cases}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "triage.json").write_text(json.dumps([
        {"req_id": "PC-019", "testability": "NON_TESTABLE", "justification": "Vague"}
    ]), encoding="utf-8")
    (tmp_path / "rejected.json").write_text(json.dumps([
        {"case": {"tc_id": "TC-PC001-X", "req_id": "PC-001"}, "reason": "Cas invalide"}
    ]), encoding="utf-8")
    (tmp_path / "run.json").write_text(json.dumps({"llm": {"model": "qwen-model-exact", "temperature": 0}}), encoding="utf-8")
    requirements = [
        Requirement(requirement_id="PC-001", original_requirement="Le pr\u00e9nom accepte Zo\u00e9 & <Martin>.", strate="A"),
        Requirement(requirement_id="PC-002", original_requirement="Le nom accepte l'apostrophe O'Neil.", strate="A"),
    ]

    report = export_run(tmp_path, requirements, delimiter=";")

    csv_path = tmp_path / "testcases.csv"
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";")
        rows = list(reader)
        assert reader.fieldnames == CSV_COLUMNS
    assert len(rows) == 2
    assert rows[0]["corps mat\u00e9rialis\u00e9"] == '{"firstName":"Zo\u00e9 & <Martin>"}'
    assert rows[0]["r\u00e9sultat attendu"] == "Propri\u00e9taire cr\u00e9\u00e9 : nom contenant ]]> et &."

    xml_path = tmp_path / "testlink.xml"
    assert xml_path.read_bytes().startswith(b"\xef\xbb\xbf")
    root = ET.parse(xml_path).getroot()
    assert root.tag == "testsuite" and root.attrib["name"] == "Petclinic - exigences"
    suites = root.findall("testsuite")
    assert len(suites) == 2
    testcases = root.findall(".//testcase")
    assert len(testcases) == 2
    assert testcases[0].attrib["name"] == "TC-PC001-01 - Nom de Zo\u00e9 & <Martin>"
    assert "Zo\u00e9 & <Martin>" in testcases[0].findtext("summary")
    assert "Le pr\u00e9nom accepte Zo\u00e9 & <Martin>." in testcases[0].findtext("summary")
    assert "l'apostrophe O'Neil" in testcases[1].findtext("summary")
    assert testcases[0].find("summary") is not None
    assert testcases[0].find("preconditions") is not None
    assert testcases[0].findtext("importance") == "3"
    assert testcases[0].findtext("execution_type") == "1"
    assert testcases[0].find("steps") is not None
    assert "]]>" in testcases[0].findtext("steps/step[3]/expectedresults")
    assert testcases[0].findtext("steps/step[3]/expectedresults") == "Propri\u00e9taire cr\u00e9\u00e9 : nom contenant ]]> et &."
    assert testcases[0].find("steps/step/expectedresults") is not None
    assert testcases[0].find("keywords/keyword[@name='PC-001']") is not None
    assert testcases[0].find("keywords/keyword[@name='valeur_limite']") is not None
    assert testcases[0].find("keywords/keyword[@name='partition']") is not None
    assert [step.findtext("step_number") for step in testcases[0].findall("steps/step")] == ["1", "2", "3"]
    assert [step.findtext("step_number") for step in testcases[1].findall("steps/step")] == ["1", "2"]
    assert all(step.find("expectedresults") is not None for tc in testcases for step in tc.findall("steps/step"))
    for testcase in testcases:
        for tag in ("summary", "preconditions", "importance", "execution_type", "steps", "keywords"):
            assert testcase.find(tag) is not None
        for step in testcase.findall("steps/step"):
            for tag in ("step_number", "actions", "expectedresults", "execution_type"):
                assert step.find(tag) is not None

    assert report["model"] == "qwen-model-exact"
    assert report["formats"]["testlink_xml"]["case_count"] == 2
    assert report["formats"]["csv_generic"]["by_requirement"] == {"PC-001": 1, "PC-002": 1}
    assert report["non_testable_requirements"][0]["req_id"] == "PC-019"
    assert any(item["reason"] == "Cas invalide" for item in report["ignored_cases"])
    assert any(item["tc_id"] == "TC-PC019-01" and item["reason"] == "Exigence NON_TESTABLE." for item in report["ignored_cases"])
    assert json.loads((tmp_path / "export_report.json").read_text(encoding="utf-8"))["model"] == "qwen-model-exact"


def test_abstract_body_is_reported_as_ignored(tmp_path):
    case = _case("TC-PC003-01", "PC-003", "Corps abstrait")
    case["request"]["body_spec"] = {"address": {"kind": "string", "length": 10}}
    (tmp_path / "cases.json").write_text(json.dumps([case]), encoding="utf-8")
    report = export_run(tmp_path)
    assert report["formats"]["csv_generic"]["case_count"] == 0
    assert "specifications abstraites" in report["ignored_cases"][0]["reason"]


def test_nested_materialized_body_is_preserved_in_csv_and_testlink(tmp_path):
    body = {"roles": [{"name": "ROLE_AB0"}]}
    case = _case("TC-PC016-01", "PC-016", "Role imbrique", body)
    (tmp_path / "deduplicated.json").write_text(json.dumps({"kept_cases": [case]}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "triage.json").write_text("[]", encoding="utf-8")
    export_run(tmp_path, [], model="qwen-test")
    with (tmp_path / "testcases.csv").open(encoding="utf-8-sig", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert row["corps mat\u00e9rialis\u00e9"] == '{"roles":[{"name":"ROLE_AB0"}]}'
    root = ET.parse(tmp_path / "testlink.xml").getroot()
    action = root.findtext(".//testcase/steps/step[1]/actions")
    assert '{"roles":[{"name":"ROLE_AB0"}]}' in action


def test_ambiguous_testlink_is_labeled_a_arbitrer(tmp_path):
    case = _case("TC-PC001-99", "PC-001", "Espaces a arbitrer", {"firstName": "  Nora "})
    case.update({"expected_status": None, "expected_result": "Arbitrer les espaces en fin.",
                 "oracle_source": "ambiguous", "ambiguous": True,
                 "ambiguity_note": "L'exigence ne precise pas les espaces en fin.",
                 "execution_status": "A_ARBITRER"})
    (tmp_path / "cases.json").write_text(json.dumps([case], ensure_ascii=False), encoding="utf-8")
    (tmp_path / "triage.json").write_text("[]", encoding="utf-8")
    report = export_run(tmp_path)
    root = ET.parse(tmp_path / "testlink.xml").getroot()
    summary = root.findtext(".//testcase/summary")
    step_result = root.findtext(".//testcase/steps/step[2]/expectedresults")
    assert "A_ARBITRER" in summary
    assert "L'exigence ne precise pas les espaces en fin." in summary
    assert "A_ARBITRER" in step_result
    assert "PASS" not in step_result and "FAIL" not in step_result
    assert report["ambiguous_case_count"] == 1
    assert report["ambiguous_by_requirement"] == {"PC-001": 1}
    assert report["execution_status_counts"] == {"A_ARBITRER": 1}


def test_export_report_uses_execution_results_when_available(tmp_path):
    case = _case("TC-PC005-01", "PC-005", "Telephone invalide")
    (tmp_path / "cases.json").write_text(json.dumps([case]), encoding="utf-8")
    (tmp_path / "execution_results.json").write_text(
        json.dumps([{"tc_id": "TC-PC005-01", "status": "ERROR"}]), encoding="utf-8"
    )

    report = export_run(tmp_path)

    assert report["execution_status_counts"] == {"ERROR": 1}


def test_xml_body_display_truncates_and_reports_real_length(tmp_path):
    long_value = "x" * 140
    case = _case("TC-PC004-01", "PC-004", "Long corps", {"city": long_value})
    (tmp_path / "cases.json").write_text(json.dumps([case]), encoding="utf-8")
    export_run(tmp_path)
    root = ET.parse(tmp_path / "testlink.xml").getroot()
    action = root.findtext(".//testcase/steps/step[1]/actions")
    assert len(long_value) > 120
    assert "longueur r\u00e9elle :" in action
    assert "151 caract\u00e8res" in action
    with (tmp_path / "testcases.csv").open(encoding="utf-8-sig", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert len(row["corps mat\u00e9rialis\u00e9"]) > 120
