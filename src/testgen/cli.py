from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

from .llm_client import LLMClient, LLMError
from .export import ExportError


def _load_llm_config(config_path: Path) -> tuple[dict, dict]:
    load_dotenv(config_path.parent / ".env")
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    llm = config["llm"]
    key_env = llm.get("api_key_env", "LLM_API_KEY")
    api_key = os.getenv(key_env)
    if api_key:
        llm["api_key"] = api_key
    llm["api_key_env"] = key_env
    ledger_path = llm.get("budget_ledger_path")
    if ledger_path:
        ledger = Path(ledger_path)
        llm["budget_ledger_path"] = str((config_path.parent / ledger).resolve() if not ledger.is_absolute() else ledger)
    return config, llm


def main() -> int:
    parser = argparse.ArgumentParser(prog="testgen")
    sub = parser.add_subparsers(dest="command", required=True)
    ping = sub.add_parser("ping", help="Verifier le backend LLM configure")
    ping.add_argument("--config", default="config.yaml")
    triage = sub.add_parser("triage", help="Classer les exigences")
    triage.add_argument("--config", default="config.yaml")
    triage.add_argument("--run-dir")
    triage.add_argument("--ignore-hint", action="store_true")
    generate = sub.add_parser("generate", help="Generer les cas depuis le triage et OpenAPI")
    generate.add_argument("--config", default="config.yaml")
    generate.add_argument("--run-dir", required=True)
    generate.add_argument("--only", required=True, help="IDs separes par des virgules, ex. PC-001,PC-005")
    generate.add_argument("--force", action="store_true", help="Regenerer aussi les exigences deja reussies dans ce run")
    export = sub.add_parser("export", help="Exporter les cas retenus en CSV generique et XML TestLink")
    export.add_argument("--config", default="config.yaml")
    export.add_argument("--run-dir", required=True)
    export.add_argument("--delimiter", help="Separateur CSV (un caractere)")
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    try:
        if args.command == "export":
            from .export import export_run
            from .loader import load_requirements
            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            requirement_path = Path(config["paths"]["requirements"])
            if not requirement_path.is_absolute():
                requirement_path = config_path.parent / requirement_path
            requirements = load_requirements(requirement_path)
            delimiter = args.delimiter or config.get("export", {}).get("csv_delimiter", ",")
            report = export_run(args.run_dir, requirements, config.get("llm", {}).get("model", "unknown"), delimiter)
            print(f"Export termine : {report['formats']['csv_generic']['case_count']} cas en CSV et TestLink XML dans {args.run_dir}")
            return 0
        config, llm = _load_llm_config(config_path)
        client = LLMClient(llm)
        if args.command == "ping":
            elapsed = client.ping()
            print(f"Connexion OK - modele : {client.model} - base_url : {client.base_url} - latence : {elapsed * 1000:.0f} ms")
            return 0
        if args.command == "generate":
            from .endpoint_catalog import EndpointCatalog
            from .generate import generate_cases
            from .loader import load_requirements
            from .models import TriageResult
            run_dir = Path(args.run_dir)
            triage_path = run_dir / "triage.json"
            triage_data = yaml.safe_load(triage_path.read_text(encoding="utf-8"))
            if not isinstance(triage_data, list):
                raise ValueError("triage.json doit contenir une liste de resultats.")
            triage_results = [TriageResult.model_validate(item) for item in triage_data]
            requirement_path = Path(config["paths"]["requirements"])
            if not requirement_path.is_absolute():
                requirement_path = config_path.parent / requirement_path
            openapi_path = Path(config["paths"]["openapi"])
            if not openapi_path.is_absolute():
                openapi_path = config_path.parent / openapi_path
            selected = {item.strip() for item in args.only.split(",") if item.strip()}
            report = generate_cases(load_requirements(requirement_path), triage_results,
                                    EndpointCatalog(openapi_path), client, run_dir, selected,
                                    config_path.parent / "prompts" / "boundary_partition.md",
                                    force=args.force)
            print(f"Generation terminee : {report['generated_case_count']} cas, {len(report['failures'])} exigence(s) en echec, {report['llm_calls']} appels LLM; voir {run_dir / 'generate_report.json'}")
            return 1 if report["failures"] else 0
        from .loader import load_requirements
        from .triage import run_triage
        run_dir = Path(args.run_dir) if args.run_dir else Path(config["paths"]["output"]) / datetime.now().strftime("%Y%m%d_%H%M%S")
        results = run_triage(load_requirements(config["paths"]["requirements"]), client,
                             "prompts/triage.md", run_dir, args.ignore_hint)
        print(f"Triage termine : {len(results)} exigences, resultat : {run_dir / 'triage.json'}")
        return 0
    except (LLMError, ExportError, OSError, KeyError, ValueError, yaml.YAMLError) as exc:
        print(f"Erreur : {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
