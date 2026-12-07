from __future__ import annotations

import hashlib
import json
import math
import random
import time
from pathlib import Path
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import requests


class LLMError(RuntimeError):
    """A safe, user-facing LLM request failure."""


class LLMClient:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.backend = config["backend"]
        self.base_url = config["base_url"].rstrip("/")
        self.model = config["model"]
        self.temperature = config.get("temperature", 0)
        self.timeout = config.get("timeout_seconds", 60)
        self.retries = min(5, max(0, int(config.get("transport_retries", config.get("retries", 5)))))
        self.requests_per_minute = int(config.get("requests_per_minute", 0) or 0)
        self.requests_per_day = int(config.get("requests_per_day", 0) or 0)
        self.tokens_per_minute = int(config.get("tokens_per_minute", 0) or 0)
        self.tokens_per_day = int(config.get("tokens_per_day", 0) or 0)
        self.min_interval_seconds = max(float(config.get("min_interval_seconds", 1.0)),
                                        60.0 / self.requests_per_minute if self.requests_per_minute > 0 else 0.0)
        ledger_path = config.get("budget_ledger_path")
        self.budget_ledger_path = Path(ledger_path) if ledger_path else None
        self._last_request_started: float | None = None
        self._token_window_events: list[list[float]] = []
        self._pending_token_reservation: tuple[int, list[float]] | None = None
        self._reservation_estimates: dict[int, int] = {}
        self.request_count = 0
        self.run_id: str | None = None
        self.wait_seconds = 0.0
        self.rate_limited_count = 0
        self.transport_retries = 0
        self.usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
        self.last_usage: dict[str, int] = {}
        self.seed = config.get("seed")
        self.max_tokens = config.get("max_tokens")
        self.api_key = config.get("api_key")
        self.api_key_env = config.get("api_key_env", "LLM_API_KEY")
        if self.backend not in {"ollama", "openai_compatible"}:
            raise ValueError(f"Unsupported LLM backend: {self.backend}")
        if self.backend == "openai_compatible" and not self.api_key:
            raise LLMError(f"Cl? API absente : d?finissez la variable {self.api_key_env} dans .env.")
        cache = config.get("cache", {})
        self.cache_enabled = bool(cache.get("enabled", False))
        self.cache_dir = Path(cache.get("directory", ".cache/llm"))

    @property
    def run_metadata(self) -> dict[str, Any]:
        """Return safe, reproducibility-relevant settings; never include credentials."""
        return {
            "backend": self.backend,
            "model": self.model,
            "base_url": self.base_url,
            "temperature": self.temperature,
            "seed": self.seed,
            "max_tokens": self.max_tokens,
            "reasoning_effort": self.config.get("reasoning_effort"),
            "min_interval_seconds": self.min_interval_seconds,
            "requests_per_minute": self.requests_per_minute or None,
            "tokens_per_minute": self.tokens_per_minute or None,
            "requests_per_day": self.requests_per_day or None,
            "tokens_per_day": self.tokens_per_day or None,
            "budget_ledger_path": str(self.budget_ledger_path) if self.budget_ledger_path else None,
        }

    @property
    def metrics(self) -> dict[str, Any]:
        day = self._ledger_day(create=False)
        daily_requests = int(day.get("requests", 0)) if day else 0
        daily_tokens = int(day.get("tokens", 0)) if day else 0
        return {"rate_limited_count": self.rate_limited_count,
                "transport_retries": self.transport_retries,
                "request_count": self.request_count,
                "wait_seconds": round(self.wait_seconds, 3),
                "tokens": dict(self.usage_totals),
                "daily_ledger_path": str(self.budget_ledger_path) if self.budget_ledger_path else None,
                "daily_requests": daily_requests,
                "daily_tokens": daily_tokens,
                "remaining_daily_requests": max(0, self.requests_per_day - daily_requests) if self.requests_per_day else None,
                "remaining_daily_tokens": max(0, self.tokens_per_day - daily_tokens) if self.tokens_per_day else None}

    def set_run_id(self, run_id: str) -> None:
        self.run_id = run_id

    def _ledger(self) -> dict[str, Any]:
        if self.budget_ledger_path is None or not self.budget_ledger_path.is_file():
            return {"days": {}}
        try:
            data = json.loads(self.budget_ledger_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("days"), dict) else {"days": {}}
        except (OSError, json.JSONDecodeError):
            raise LLMError("Le registre de budget journalier est illisible; aucune requete n'a ete envoyee.") from None

    def _ledger_day(self, *, create: bool = True) -> dict[str, Any] | None:
        if self.budget_ledger_path is None:
            return None
        ledger = self._ledger()
        day_key = date.today().isoformat()
        if not create and day_key not in ledger["days"]:
            return None
        day = ledger["days"].setdefault(day_key, {"requests": 0, "tokens": 0, "reserved_tokens": 0, "runs": {}})
        return day

    def _save_ledger_day(self, day: dict[str, Any]) -> None:
        if self.budget_ledger_path is None:
            return
        ledger = self._ledger()
        ledger["days"][date.today().isoformat()] = day
        self.budget_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.budget_ledger_path.with_suffix(self.budget_ledger_path.suffix + ".tmp")
        temporary.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.budget_ledger_path)

    def _check_daily_requests(self) -> None:
        if self.requests_per_day and self.budget_ledger_path is not None:
            day = self._ledger_day(create=False) or {"requests": 0}
            if int(day.get("requests", 0)) >= self.requests_per_day:
                raise LLMError(f"Budget journalier atteint : {self.requests_per_day} requetes maximum.")

    def _record_request(self) -> None:
        self._check_daily_requests()
        self.request_count += 1
        day = self._ledger_day()
        if day is not None:
            day["requests"] = int(day.get("requests", 0)) + 1
            if self.run_id:
                run = day.setdefault("runs", {}).setdefault(self.run_id, {"requests": 0, "tokens": 0})
                run["requests"] += 1
            self._save_ledger_day(day)

    @staticmethod
    def _estimated_tokens(payload: dict[str, Any]) -> int:
        prompt_chars = sum(len(item.get("content", "")) for item in payload.get("messages", []) if isinstance(item, dict))
        prompt_estimate = math.ceil(prompt_chars / 4.0)
        return prompt_estimate + int(payload.get("max_tokens", payload.get("max_completion_tokens", 0)) or 0)

    def _reserve_token_budget(self, estimate: int) -> list[float]:
        if self.tokens_per_minute and estimate > self.tokens_per_minute:
            raise LLMError(f"Un appel estime a {estimate} tokens depasse le plafond de {self.tokens_per_minute} tokens/minute; reduisez le contexte ou max_tokens.")
        self._check_daily_requests()
        now = time.monotonic()
        self._token_window_events = [event for event in self._token_window_events if now - event[0] < 60.0]
        if self.tokens_per_minute:
            while sum(event[1] for event in self._token_window_events) + estimate > self.tokens_per_minute:
                oldest = min(event[0] for event in self._token_window_events)
                delay = max(0.0, 60.0 - (now - oldest))
                if delay:
                    time.sleep(delay)
                    self.wait_seconds += delay
                now = time.monotonic()
                self._token_window_events = [event for event in self._token_window_events if now - event[0] < 60.0]
        day = self._ledger_day()
        if day is not None and self.tokens_per_day:
            committed = int(day.get("tokens", 0)) + int(day.get("reserved_tokens", 0))
            if committed + estimate > self.tokens_per_day:
                raise LLMError(f"Budget journalier de tokens atteint : {self.tokens_per_day} tokens maximum.")
            day["reserved_tokens"] = int(day.get("reserved_tokens", 0)) + estimate
            self._save_ledger_day(day)
        event = [time.monotonic(), float(estimate)]
        self._token_window_events.append(event)
        self._reservation_estimates[id(event)] = estimate
        return event

    def _settle_token_budget(self, event: list[float], actual_tokens: int | None, *, failed: bool = False) -> None:
        original_estimate = self._reservation_estimates.pop(id(event), 0)
        if event in self._token_window_events:
            if failed:
                self._token_window_events.remove(event)
            else:
                event[1] = float(original_estimate if actual_tokens is None else actual_tokens)
        day = self._ledger_day(create=False)
        if day is None:
            return
        reserved = int(day.get("reserved_tokens", 0))
        day["reserved_tokens"] = max(0, reserved - original_estimate)
        charged = 0 if failed else (original_estimate if actual_tokens is None else actual_tokens)
        day["tokens"] = int(day.get("tokens", 0)) + charged
        if self.run_id:
            run = day.setdefault("runs", {}).setdefault(self.run_id, {"requests": 0, "tokens": 0})
            run["tokens"] += charged
        self._save_ledger_day(day)

    def _throttle(self) -> None:
        now = time.monotonic()
        if self._last_request_started is not None:
            remaining = self.min_interval_seconds - (now - self._last_request_started)
            if remaining > 0:
                time.sleep(remaining)
                self.wait_seconds += remaining
        self._last_request_started = time.monotonic()

    def _headers(self) -> dict[str, str]:
        if self.backend != "openai_compatible":
            return {}
        return {"Authorization": f"Bearer {self.api_key}"}

    def _backoff(self, attempt: int, response: requests.Response | None = None) -> None:
        delays: list[float] = []
        if response is not None:
            headers = response.headers
            retry_after = headers.get("Retry-After")
            if retry_after:
                try:
                    delays.append(max(0.0, float(retry_after)))
                except ValueError:
                    try:
                        parsed = parsedate_to_datetime(retry_after)
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=timezone.utc)
                        delays.append(max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds()))
                    except (TypeError, ValueError, OverflowError):
                        pass
            if headers.get("Retry-After-Ms"):
                try:
                    delays.append(max(0.0, float(headers["Retry-After-Ms"]) / 1000.0))
                except ValueError:
                    pass
            for header in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset", "ratelimit-reset"):
                raw = headers.get(header)
                if raw:
                    try:
                        value = raw.strip().lower()
                        factor = 60.0 if value.endswith("m") else (0.001 if value.endswith("ms") else 1.0)
                        value = value[:-2] if value.endswith("ms") else value[:-1] if value.endswith("m") or value.endswith("s") else value
                        delays.append(max(0.0, float(value) * factor))
                    except ValueError:
                        continue
        delay = max(delays) if delays else min(2.0 ** attempt, 60.0) * random.uniform(0.8, 1.2)
        delay = min(max(delay, 0.0), 60.0)
        if delay:
            time.sleep(delay)
            self.wait_seconds += delay

    @staticmethod
    def _status_error(status: int, retries: int) -> LLMError:
        if status == 401:
            return LLMError("HTTP 401 : cle API invalide ou region/base_url incompatible. Verifiez LLM_API_KEY et que la cle et l'URL appartiennent au meme compte, workspace et region.")
        if status == 429:
            return LLMError(f"HTTP 429 : limite de debit atteinte apres {retries} nouvelle(s) tentative(s). Reessayez plus tard ou verifiez vos quotas.")
        if 500 <= status <= 599:
            return LLMError(f"HTTP {status} : erreur temporaire du service LLM apres {retries} nouvelle(s) tentative(s). Reessayez plus tard.")
        return LLMError(f"HTTP {status} : requete refusee. Verifiez le modele, la region et les parametres.")

    def _request(self, method: str, url: str, *, json_body: dict[str, Any] | None = None) -> requests.Response:
        retried = 0
        while True:
            try:
                self._check_daily_requests()
                self._throttle()
                self._record_request()
                response = requests.request(method, url, json=json_body, headers=self._headers(), timeout=self.timeout)
            except requests.RequestException as exc:
                if retried < self.retries:
                    self._backoff(retried)
                    retried += 1
                    self.transport_retries += 1
                    continue
                raise LLMError(f"Connexion au service LLM impossible apr?s {retried} nouvelle(s) tentative(s) ({type(exc).__name__}). V?rifiez base_url et le r?seau.") from None
            if response.status_code == 401:
                raise self._status_error(401, retried)
            if response.status_code == 429 or 500 <= response.status_code <= 599:
                if response.status_code == 429:
                    self.rate_limited_count += 1
                if retried < self.retries:
                    self._backoff(retried, response)
                    retried += 1
                    self.transport_retries += 1
                    continue
                raise self._status_error(response.status_code, retried)
            if not response.ok:
                raise self._status_error(response.status_code, retried)
            return response

    def ping(self) -> float:
        """Check the configured model service and return elapsed seconds."""
        if self.backend == "ollama":
            url = f"{self.base_url}/api/tags"
        else:
            url = f"{self.base_url}/models"
        started = time.perf_counter()
        response = self._request("GET", url)
        elapsed = time.perf_counter() - started
        try:
            response.json()
        except ValueError:
            raise LLMError("Le service a r?pondu, mais sa r?ponse n?est pas un JSON valide.") from None
        return elapsed

    def _cache_key(self, prompt: str, system: str, response_format: bool) -> str:
        parameters = {
            "backend": self.backend,
            "base_url": self.base_url,
            "temperature": self.temperature,
            "seed": self.seed,
            "max_tokens": self.max_tokens,
            "system": system,
            "response_format": response_format,
        }
        material = json.dumps({"prompt": prompt, "model": self.model, "parameters": parameters}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def chat_json(self, prompt: str, system: str = "R?ponds uniquement en JSON valide.") -> tuple[Any, str]:
        if "json" not in system.lower() and "json" not in prompt.lower():
            prompt = f"R?ponds uniquement avec un objet JSON valide.\n{prompt}"
        cache_key = self._cache_key(prompt, system, True)
        cache_file = self.cache_dir / f"{cache_key}.json"
        if self.cache_enabled and cache_file.is_file():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            return cached["parsed"], cached["raw"]

        url = f"{self.base_url}/api/chat" if self.backend == "ollama" else f"{self.base_url}/chat/completions"
        if self.backend == "ollama":
            payload: dict[str, Any] = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "options": {"temperature": self.temperature},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            }
            if self.seed is not None:
                payload["options"]["seed"] = self.seed
        else:
            payload = {
                "model": self.model,
                "temperature": self.temperature,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            }
            if self.seed is not None:
                payload["seed"] = self.seed
            if self.max_tokens is not None:
                payload["max_tokens"] = self.max_tokens
            if self.config.get("reasoning_effort") is not None:
                payload["reasoning_effort"] = self.config["reasoning_effort"]

        response = self._post_json_with_fallback(url, payload)
        try:
            data = response.json()
            usage = data.get("usage", {}) if isinstance(data, dict) else {}
            details = usage.get("completion_tokens_details", {}) if isinstance(usage, dict) else {}
            has_usage = isinstance(usage, dict) and ("prompt_tokens" in usage or "completion_tokens" in usage)
            self.last_usage = {
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "reasoning_tokens": int(details.get("reasoning_tokens", usage.get("reasoning_tokens", 0)) or 0),
            }
            for name, value in self.last_usage.items():
                self.usage_totals[name] += value
            if self._pending_token_reservation is not None:
                estimate, event = self._pending_token_reservation
                actual = self.last_usage["prompt_tokens"] + self.last_usage["completion_tokens"] if has_usage else None
                self._settle_token_budget(event, actual)
                self._pending_token_reservation = None
            content = data.get("message", {}).get("content") if self.backend == "ollama" else data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("missing text content")
            parsed = extract_json(content)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            if self._pending_token_reservation is not None:
                estimate, event = self._pending_token_reservation
                self._settle_token_budget(event, None)
                self._pending_token_reservation = None
            raise LLMError(f"R?ponse LLM illisible : {type(exc).__name__}.") from None
        if self.cache_enabled:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps({"parsed": parsed, "raw": content}, ensure_ascii=False), encoding="utf-8")
        return parsed, content

    def _post_json_with_fallback(self, url: str, payload: dict[str, Any]) -> requests.Response:
        retried = 0
        estimated_tokens = self._estimated_tokens(payload)
        while True:
            reservation = self._reserve_token_budget(estimated_tokens)
            try:
                self._check_daily_requests()
                self._throttle()
                self._record_request()
                response = requests.post(url, json=payload, headers=self._headers(), timeout=self.timeout)
            except requests.RequestException as exc:
                self._settle_token_budget(reservation, None, failed=True)
                if retried < self.retries:
                    self._backoff(retried)
                    retried += 1
                    self.transport_retries += 1
                    continue
                raise LLMError(f"Connexion au service LLM impossible apr?s {retried} nouvelle(s) tentative(s) ({type(exc).__name__}). V?rifiez base_url et le r?seau.") from None
            if response.status_code == 400 and "response_format" in payload:
                try:
                    error_text = response.text.lower()
                except Exception:
                    error_text = ""
                unsupported = any(token in error_text for token in ("response_format", "json_object", "unsupported", "not support", "unknown parameter", "unrecognized"))
                if unsupported:
                    self._settle_token_budget(reservation, None, failed=True)
                    fallback = dict(payload)
                    fallback.pop("response_format", None)
                    return self._post_json_with_fallback(url, fallback)
            if response.status_code == 401:
                self._settle_token_budget(reservation, None, failed=True)
                raise self._status_error(401, retried)
            if response.status_code == 429 or 500 <= response.status_code <= 599:
                if response.status_code == 429:
                    self.rate_limited_count += 1
                    self._settle_token_budget(reservation, None, failed=True)
                else:
                    self._settle_token_budget(reservation, None)
                if retried < self.retries:
                    self._backoff(retried, response)
                    retried += 1
                    self.transport_retries += 1
                    continue
                raise self._status_error(response.status_code, retried)
            if not response.ok:
                self._settle_token_budget(reservation, None, failed=True)
                raise self._status_error(response.status_code, retried)
            self._pending_token_reservation = (estimated_tokens, reservation)
            return response


def extract_json(text: str) -> Any:
    """Extract a JSON value from plain text or a fenced JSON response."""
    import re
    candidate = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", candidate, re.IGNORECASE | re.DOTALL)
    if fenced:
        candidate = fenced.group(1)
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        starts = [index for index in (candidate.find("{"), candidate.find("[")) if index >= 0]
        if not starts:
            raise LLMError("Le mod?le n?a pas renvoy? de contenu JSON exploitable.") from None
        try:
            return json.JSONDecoder().raw_decode(candidate[min(starts):])[0]
        except json.JSONDecodeError:
            raise LLMError("Le mod?le a renvoy? un JSON invalide.") from None
