from __future__ import annotations

import hashlib
import json
import random
import time
from pathlib import Path
from datetime import datetime, timezone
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
        self.min_interval_seconds = max(0.0, float(config.get("min_interval_seconds", 1.0)))
        self._last_request_started: float | None = None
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
        }

    @property
    def metrics(self) -> dict[str, Any]:
        return {"rate_limited_count": self.rate_limited_count,
                "transport_retries": self.transport_retries,
                "wait_seconds": round(self.wait_seconds, 3),
                "tokens": dict(self.usage_totals)}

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
                self._throttle()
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
            self.last_usage = {
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "reasoning_tokens": int(details.get("reasoning_tokens", usage.get("reasoning_tokens", 0)) or 0),
            }
            for name, value in self.last_usage.items():
                self.usage_totals[name] += value
            content = data.get("message", {}).get("content") if self.backend == "ollama" else data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("missing text content")
            parsed = extract_json(content)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"R?ponse LLM illisible : {type(exc).__name__}.") from None
        if self.cache_enabled:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps({"parsed": parsed, "raw": content}, ensure_ascii=False), encoding="utf-8")
        return parsed, content

    def _post_json_with_fallback(self, url: str, payload: dict[str, Any]) -> requests.Response:
        retried = 0
        while True:
            try:
                self._throttle()
                response = requests.post(url, json=payload, headers=self._headers(), timeout=self.timeout)
            except requests.RequestException as exc:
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
                    fallback = dict(payload)
                    fallback.pop("response_format", None)
                    return self._request("POST", url, json_body=fallback)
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
