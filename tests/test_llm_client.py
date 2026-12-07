from __future__ import annotations
import json
from pathlib import Path
import requests
import pytest
from testgen.llm_client import LLMClient, LLMError, extract_json

class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {"choices": [{"message": {"content": '{"ok": true}'}}]}
        self.text = text
        self.headers = {}
        self.ok = 200 <= status < 400
    def json(self):
        return self._payload

@pytest.fixture
def config(tmp_path):
    return {"backend": "openai_compatible", "base_url": "https://llm.example/v1", "model": "qwen-test",
            "api_key": "secret-test-key", "api_key_env": "LLM_API_KEY", "temperature": 0,
            "seed": 7, "max_tokens": 100, "retries": 2, "cache": {"enabled": False, "directory": str(tmp_path / "cache")}}

def test_extract_json_fenced_and_embedded():
    assert extract_json('answer ```json\n{"ok": true}\n```') == {"ok": True}
    assert extract_json('prefix [1, 2] suffix') == [1, 2]

def test_ping_reports_latency_without_exposing_key(monkeypatch, config):
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse(payload={"data": []})
    monkeypatch.setattr(requests, "request", request)
    client = LLMClient(config)
    elapsed = client.ping()
    assert elapsed >= 0
    assert calls[0][1] == "https://llm.example/v1/models"
    assert calls[0][2]["headers"]["Authorization"] == "Bearer secret-test-key"
    assert "secret-test-key" not in json.dumps(client.run_metadata)

def test_401_is_clear_and_not_retried(monkeypatch, config):
    calls = []
    monkeypatch.setattr(requests, "request", lambda *a, **k: (calls.append(1) or FakeResponse(401)))
    with pytest.raises(LLMError, match="HTTP 401.*LLM_API_KEY.*region"): 
        LLMClient(config).ping()
    assert len(calls) == 1

def test_429_retries_with_backoff_then_succeeds(monkeypatch, config):
    config["min_interval_seconds"] = 0
    responses = iter([FakeResponse(429), FakeResponse(200, {"data": []})])
    waits = []
    monkeypatch.setattr(requests, "request", lambda *a, **k: next(responses))
    monkeypatch.setattr("testgen.llm_client.time.sleep", waits.append)
    client = LLMClient(config)
    assert client.ping() >= 0
    assert len(waits) == 1 and 0.8 <= waits[0] <= 1.2
    assert client.metrics["rate_limited_count"] == 1
    assert client.metrics["transport_retries"] == 1


def test_retry_after_and_rate_limit_reset_are_respected_and_capped(monkeypatch, config):
    config["min_interval_seconds"] = 0
    first = FakeResponse(429)
    first.headers = {"Retry-After": "4", "x-ratelimit-reset-requests": "6s"}
    responses = iter([first, FakeResponse(200, {"data": []})])
    waits = []
    monkeypatch.setattr(requests, "request", lambda *a, **k: next(responses))
    monkeypatch.setattr("testgen.llm_client.time.sleep", waits.append)
    client = LLMClient(config)
    client.ping()
    assert waits == [6]
    assert client.metrics["wait_seconds"] == 6

    first.headers = {"Retry-After": "90"}
    client._backoff(0, first)
    assert waits[-1] == 60


def test_transport_retry_limit_is_five_and_5xx_does_not_count_as_rate_limit(monkeypatch, config):
    config["transport_retries"] = 99
    config["min_interval_seconds"] = 0
    calls, waits = [], []
    monkeypatch.setattr(requests, "request", lambda *a, **k: (calls.append(1) or FakeResponse(503)))
    monkeypatch.setattr("testgen.llm_client.time.sleep", waits.append)
    client = LLMClient(config)
    with pytest.raises(LLMError, match="HTTP 503"):
        client.ping()
    assert len(calls) == 6
    assert client.metrics["transport_retries"] == 5
    assert len(waits) == 5
    assert client.metrics["rate_limited_count"] == 0


def test_minimum_interval_wait_is_recorded(monkeypatch, config):
    config["min_interval_seconds"] = 1.25
    waits = []
    monkeypatch.setattr("testgen.llm_client.time.monotonic", lambda: 10.0)
    monkeypatch.setattr("testgen.llm_client.time.sleep", waits.append)
    client = LLMClient(config)
    client._last_request_started = 10.0
    client._throttle()
    assert waits == [1.25]
    assert client.metrics["wait_seconds"] == 1.25


def test_token_pacing_and_daily_ledger_reconcile_actual_usage(monkeypatch, config, tmp_path):
    config.update({"min_interval_seconds": 0, "tokens_per_minute": 60, "tokens_per_day": 90,
                  "requests_per_day": 10, "max_tokens": 20,
                  "budget_ledger_path": str(tmp_path / "daily.json")})
    now = {"value": 0.0}
    waits = []
    monkeypatch.setattr("testgen.llm_client.time.monotonic", lambda: now["value"])
    def sleep(delay):
        waits.append(delay)
        now["value"] += delay
    monkeypatch.setattr("testgen.llm_client.time.sleep", sleep)
    payload = {"choices": [{"message": {"content": "{\"ok\":true}"}}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 10}}
    calls = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: (calls.append(1) or FakeResponse(payload=payload)))
    client = LLMClient(config)
    client.chat_json("x" * 120)
    client.chat_json("x" * 120)
    assert waits == [60.0]
    assert client.metrics["tokens"] == {"prompt_tokens": 40, "completion_tokens": 20, "reasoning_tokens": 0}
    ledger = json.loads((tmp_path / "daily.json").read_text(encoding="utf-8"))
    day = next(iter(ledger["days"].values()))
    assert day["requests"] == 2
    assert day["tokens"] == 60
    assert day["reserved_tokens"] == 0
    assert len(calls) == 2


def test_daily_request_budget_stops_before_network(monkeypatch, config, tmp_path):
    config.update({"min_interval_seconds": 0, "requests_per_day": 1,
                  "budget_ledger_path": str(tmp_path / "daily.json")})
    calls = []
    monkeypatch.setattr(requests, "request", lambda *a, **k: (calls.append(1) or FakeResponse(payload={"data": []})))
    client = LLMClient(config)
    client.ping()
    with pytest.raises(LLMError, match="Budget journalier atteint"):
        client.ping()
    assert len(calls) == 1

def test_5xx_exhaustion_has_clear_message(monkeypatch, config):
    monkeypatch.setattr(requests, "request", lambda *a, **k: FakeResponse(503))
    monkeypatch.setattr("testgen.llm_client.time.sleep", lambda _: None)
    with pytest.raises(LLMError, match="HTTP 503.*service LLM"):
        LLMClient(config).ping()

def test_json_mode_falls_back_when_provider_rejects_it(monkeypatch, config):
    first = FakeResponse(400, text="response_format json_object unsupported")
    fallback = FakeResponse()
    post_calls = []
    responses = iter([first, fallback])
    monkeypatch.setattr(requests, "post", lambda *a, **k: (post_calls.append(k["json"]) or next(responses)))
    result, raw = LLMClient(config).chat_json("Le format JSON est exigé.")
    assert result == {"ok": True}
    assert "json" in post_calls[0]["response_format"]["type"]
    assert "response_format" not in post_calls[1]
    assert raw == '{"ok": true}'

def test_disk_cache_avoids_second_call_and_excludes_key(monkeypatch, config, tmp_path):
    config["cache"] = {"enabled": True, "directory": str(tmp_path / "cache")}
    calls = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: (calls.append(1) or FakeResponse()))
    client = LLMClient(config)
    first = client.chat_json("JSON please")
    second = client.chat_json("JSON please")
    assert first == second
    assert len(calls) == 1
    cached = next((tmp_path / "cache").glob("*.json")).read_text(encoding="utf-8")
    assert "secret-test-key" not in cached
    assert "qwen-test" not in cached
