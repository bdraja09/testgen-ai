import json
from testgen.loader import load_requirements
from testgen.models import TriageResult
from testgen.triage import run_triage

class FakeClient:
    model = "mock"
    run_metadata = {"backend": "mock", "model": "mock-qwen", "base_url": "https://mock.invalid", "temperature": 0}
    def chat_json(self, prompt):
        req_id = json.loads(prompt.split("Exigence :\n", 1)[1])["requirement_id"]
        is_vague = req_id in {"PC-019", "PC-020", "PC-021"}
        technique = (
            "table_decision" if req_id in {"PC-017", "PC-018"}
            else "aucune" if is_vague
            else "valeurs_limites_partitions"
        )
        return ({"req_id": req_id, "testability": "NON_TESTABLE" if is_vague else "TESTABLE",
                 "technique": technique,
                 "justification": "Exigence vague." if is_vague else "Crit?re mesurable.",
                 "reformulation": "D?finir un seuil mesurable." if is_vague else None}, "{}")

def test_load_csv_and_triage_mock(tmp_path):
    requirements = load_requirements("data/exigences_petclinic_brouillon.csv")
    assert len(requirements) == 21
    assert requirements[0].strate == "A"
    results = run_triage(requirements, FakeClient(), "prompts/triage.md", tmp_path)
    assert len(results) == 21
    assert [r.req_id for r in results if r.testability == "NON_TESTABLE"] == ["PC-019", "PC-020", "PC-021"]
    assert [(r.req_id, r.technique, r.hint_agreement) for r in results if r.req_id in {"PC-017", "PC-018"}] == [
        ("PC-017", "table_decision", True),
        ("PC-018", "table_decision", True),
    ]
    assert [r.hint_agreement for r in results if r.req_id in {"PC-019", "PC-020", "PC-021"}] == [True, True, True]
    assert (tmp_path / "triage.json").exists()
    assert (tmp_path / "raw/triage/PC-001.prompt.txt").exists()
    metadata = (tmp_path / "run.json").read_text(encoding="utf-8")
    assert '"model": "mock-qwen"' in metadata
    assert '"temperature": 0' in metadata
    assert "api_key" not in metadata
