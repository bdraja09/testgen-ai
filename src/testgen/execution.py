from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .endpoint_catalog import EndpointCatalog


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _validate_local_base_url(base_url: str) -> None:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in _LOOPBACK_HOSTS:
        raise ValueError("Le test runner accepte uniquement un SUT HTTP(S) local (localhost/loopback).")


def _owner_id(response: requests.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        owner = payload.get("owner")
        for value in (payload.get("id"), payload.get("ownerId"),
                      owner.get("id") if isinstance(owner, dict) else None):
            if value is not None:
                return str(value)
    location = response.headers.get("Location", "")
    match = re.search(r"/(\d+)/?$", urlparse(location).path)
    return match.group(1) if match else None


def execute_run(run_dir: str | Path, base_url: str, catalog: EndpointCatalog,
                timeout_seconds: float = 10.0, session: Any = None) -> dict[str, Any]:
    _validate_local_base_url(base_url)
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds doit etre strictement positif.")
    run_path = Path(run_dir)
    cases = json.loads((run_path / "materialized_cases.json").read_text(encoding="utf-8-sig"))
    if not isinstance(cases, list):
        raise ValueError("materialized_cases.json doit contenir une liste de cas.")
    client = session or requests.Session()
    results: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        case_id = str(case.get("tc_id", f"<index-{index}>")) if isinstance(case, dict) else f"<index-{index}>"
        result: dict[str, Any] = {
            "tc_id": case_id,
            "req_id": str(case.get("req_id", "")) if isinstance(case, dict) else "",
            "status": "ERROR",
            "expected_status": case.get("expected_status") if isinstance(case, dict) else None,
            "actual_status": None,
            "cleanup_status": "NOT_REQUIRED",
            "reason": "",
        }
        try:
            if not isinstance(case, dict):
                raise ValueError("Le cas doit etre un objet JSON.")
            if case.get("ambiguous") or case.get("expected_status") is None:
                result.update(status="A_ARBITRER", reason="Cas ambigu: aucun statut d'execution automatique.")
                results.append(result)
                continue
            request_spec = case.get("request")
            if not isinstance(request_spec, dict):
                raise ValueError("request doit etre un objet.")
            preconditions = str(case.get("preconditions") or "").strip()
            normalized_preconditions = unicodedata.normalize("NFKD", preconditions.casefold())
            normalized_preconditions = "".join(
                char for char in normalized_preconditions if not unicodedata.combining(char)
            ).strip(" .")
            if normalized_preconditions not in {"", "aucune", "aucun", "none"}:
                result.update(status="SKIPPED", reason="Preconditions non automatisees par le runner.")
                results.append(result)
                continue
            if request_spec.get("auth_profile") != "anonymous":
                result.update(status="SKIPPED", reason="Profil d'authentification non configure pour cette execution.")
                results.append(result)
                continue
            method = str(request_spec.get("method", "")).upper()
            if method not in _ALLOWED_METHODS:
                result.update(status="SKIPPED", reason=f"Methode HTTP non prise en charge: {method or '<vide>'}.")
                results.append(result)
                continue
            path = str(request_spec.get("path", ""))
            path_params = request_spec.get("path_params", {})
            if not isinstance(path_params, dict):
                raise ValueError("path_params doit etre un objet.")
            for name, value in path_params.items():
                path = path.replace("{" + str(name) + "}", str(value))
            if re.search(r"\{[^{}]+\}", path):
                result.update(status="SKIPPED", reason="Parametre de chemin requis mais non fourni.")
                results.append(result)
                continue
            if method in {"PUT", "PATCH", "DELETE"}:
                result.update(status="SKIPPED", reason="Operation modificatrice sans fixture et nettoyage deterministes.")
                results.append(result)
                continue
            if method == "POST" and path != "/owners":
                result.update(status="SKIPPED", reason="Creation sans strategie de fixture/nettoyage deterministe.")
                results.append(result)
                continue
            body = request_spec.get("materialized_body")
            if request_spec.get("body_spec") and body is None:
                raise ValueError("Le corps abstrait doit etre materialise avant execution.")
            if body is not None and not isinstance(body, dict):
                raise ValueError("materialized_body doit etre un objet JSON.")
            headers = request_spec.get("headers", {})
            if not isinstance(headers, dict):
                raise ValueError("headers doit etre un objet.")
            url = base_url.rstrip("/") + "/" + path.lstrip("/")
            response = client.request(
                method,
                url,
                json=body if method in {"POST", "PUT", "PATCH"} else None,
                headers=headers,
                timeout=timeout_seconds,
                allow_redirects=False,
            )
            result["actual_status"] = response.status_code
            result["status"] = "PASS" if response.status_code == case["expected_status"] else "FAIL"
            result["reason"] = (
                "Statut HTTP conforme." if result["status"] == "PASS"
                else f"Statut HTTP attendu {case['expected_status']}, recu {response.status_code}."
            )
            if method == "POST" and path == "/owners" and 200 <= response.status_code < 300:
                created_id = _owner_id(response)
                delete_endpoint = catalog.find("DELETE", "/owners/{ownerId}", "owners")
                if created_id is None or delete_endpoint is None:
                    result["cleanup_status"] = "ERROR"
                    result["cleanup_error"] = "Identifiant de ressource ou endpoint DELETE OpenAPI introuvable."
                    if result["status"] == "PASS":
                        result["status"] = "ERROR"
                else:
                    delete_path = delete_endpoint["path"].replace("{ownerId}", created_id)
                    cleanup_response = client.request(
                        "DELETE",
                        base_url.rstrip("/") + "/" + delete_path.lstrip("/"),
                        timeout=timeout_seconds,
                        allow_redirects=False,
                    )
                    result["cleanup_status"] = "PASS" if 200 <= cleanup_response.status_code < 300 else "ERROR"
                    if result["cleanup_status"] == "ERROR":
                        result["cleanup_error"] = f"Nettoyage HTTP {cleanup_response.status_code} pour ownerId={created_id}."
                        if result["status"] == "PASS":
                            result["status"] = "ERROR"
        except requests.RequestException as exc:
            result.update(status="ERROR", reason=f"Erreur de transport: {type(exc).__name__}: {exc}")
        except (ValueError, TypeError, KeyError) as exc:
            result.update(status="ERROR", reason=str(exc))
        results.append(result)

    counts: dict[str, int] = {}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    report = {
        "run_id": run_path.name,
        "sut_base_url": base_url,
        "case_count": len(results),
        "status_counts": dict(sorted(counts.items())),
        "results": results,
    }
    (run_path / "execution_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_path / "execution_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
