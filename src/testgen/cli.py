from __future__ import annotations

import argparse
import json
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
    validate = sub.add_parser("validate", help="Valider les cas generes et isoler les rejets")
    validate.add_argument("--config", default="config.yaml")
    validate.add_argument("--run-dir", required=True)
    validate.add_argument("--input", default="generated.json")
    deduplicate = sub.add_parser("deduplicate", help="Supprimer les doublons exacts et similaires")
    deduplicate.add_argument("--config", default="config.yaml")
    deduplicate.add_argument("--run-dir", required=True)
    deduplicate.add_argument("--threshold", type=float, default=0.9)
    materialize = sub.add_parser("materialize", help="Materialiser les ValueSpec des cas dedoublonnes")
    materialize.add_argument("--run-dir", required=True)
    materialize.add_argument("--input", default="deduplicated.json")
    run_tests = sub.add_parser("run-tests", help="Executer les cas materialises sur le SUT local")
    run_tests.add_argument("--config", default="config.yaml")
    run_tests.add_argument("--run-dir", required=True)
    run_tests.add_argument("--timeout", type=float, default=10.0)
    metrics = sub.add_parser("metrics", help="Calculer qualité, rappel et non-redondance")
    metrics.add_argument("--config", default="config.yaml")
    metrics.add_argument("--run-dir", required=True)
    compare = sub.add_parser("compare", help="Comparer les métriques de deux runs")
    compare.add_argument("--before-run", required=True)
    compare.add_argument("--after-run", required=True)
    all_stages = sub.add_parser("all", help="Executer toutes les etapes du pipeline")
    all_stages.add_argument("--config", default="config.yaml")
    all_stages.add_argument("--run-dir", required=True)
    all_stages.add_argument("--only", help="IDs separes par des virgules; omis = toutes les exigences testables")
    all_stages.add_argument("--ignore-hint", action="store_true")
    all_stages.add_argument("--force", action="store_true")
    export = sub.add_parser("export", help="Exporter les cas retenus en CSV generique et XML TestLink")
    export.add_argument("--config", default="config.yaml")
    export.add_argument("--run-dir", required=True)
    export.add_argument("--delimiter", help="Separateur CSV (un caractere)")
    args = parser.parse_args()
    config_path = Path(getattr(args, "config", "config.yaml")).resolve()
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
        if args.command == "validate":
            from .endpoint_catalog import EndpointCatalog
            from .loader import load_requirements
            from .models import TriageResult
            from .validation import validate_run

            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            requirement_path = Path(config["paths"]["requirements"])
            if not requirement_path.is_absolute():
                requirement_path = config_path.parent / requirement_path
            openapi_path = Path(config["paths"]["openapi"])
            if not openapi_path.is_absolute():
                openapi_path = config_path.parent / openapi_path
            triage_data = yaml.safe_load((Path(args.run_dir) / "triage.json").read_text(encoding="utf-8"))
            if not isinstance(triage_data, list):
                raise ValueError("triage.json doit contenir une liste de resultats.")
            report = validate_run(load_requirements(requirement_path),
                                  [TriageResult.model_validate(item) for item in triage_data],
                                  EndpointCatalog(openapi_path), args.run_dir, args.input)
            print(f"Validation terminee : {report['accepted_case_count']} accepte(s), {report['rejected_case_count']} rejete(s); voir {Path(args.run_dir) / 'validation_report.json'}")
            return 1 if report["rejected_case_count"] else 0
        if args.command == "deduplicate":
            from .deduplication import deduplicate_run
            from .loader import load_requirements

            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            requirement_path = Path(config["paths"]["requirements"])
            if not requirement_path.is_absolute():
                requirement_path = config_path.parent / requirement_path
            report = deduplicate_run(args.run_dir, load_requirements(requirement_path), args.threshold)
            print(f"Dedoublonnage termine : {report['before_count']} avant, {report['after_count']} apres; voir {Path(args.run_dir) / 'dedup_report.json'}")
            return 0
        if args.command == "materialize":
            from .materialize import materialize_run

            report = materialize_run(args.run_dir, args.input)
            print(f"Materialisation terminee : {report['materialized_case_count']} cas, {report['failed_case_count']} echec(s); voir {Path(args.run_dir) / 'materialization_report.json'}")
            return 1 if report["failed_case_count"] else 0
        if args.command == "run-tests":
            from .endpoint_catalog import EndpointCatalog
            from .execution import execute_run

            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            openapi_path = Path(config["paths"]["openapi"])
            if not openapi_path.is_absolute():
                openapi_path = config_path.parent / openapi_path
            report = execute_run(args.run_dir, config["sut"]["base_url"],
                                 EndpointCatalog(openapi_path), args.timeout)
            print(f"Execution terminee : {report['case_count']} cas; statuts {report['status_counts']}; voir {Path(args.run_dir) / 'execution_report.json'}")
            return 1 if report["status_counts"].get("FAIL", 0) or report["status_counts"].get("ERROR", 0) else 0
        if args.command == "metrics":
            from .metrics import compute_metrics

            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            reference_path = Path(config["paths"]["reference"])
            if not reference_path.is_absolute():
                reference_path = config_path.parent / reference_path
            report = compute_metrics(args.run_dir, reference_path)
            print(f"Metriques calculees : rappel {report['completeness']['recall']}, acceptation {report['quality']['acceptance_rate']}; voir {Path(args.run_dir) / 'metrics.json'}")
            return 0
        if args.command == "compare":
            from .metrics import compare_metrics

            report = compare_metrics(args.before_run, args.after_run)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        config, llm = _load_llm_config(config_path)
        client = LLMClient(llm)
        if args.command == "all":
            from .deduplication import deduplicate_run
            from .endpoint_catalog import EndpointCatalog
            from .execution import execute_run
            from .export import export_run
            from .generate import generate_cases
            from .loader import load_requirements
            from .materialize import materialize_run
            from .metrics import compute_metrics
            from .triage import run_triage
            from .validation import validate_run

            requirements_path = Path(config["paths"]["requirements"])
            if not requirements_path.is_absolute():
                requirements_path = config_path.parent / requirements_path
            openapi_path = Path(config["paths"]["openapi"])
            if not openapi_path.is_absolute():
                openapi_path = config_path.parent / openapi_path
            requirements = load_requirements(requirements_path)
            catalog = EndpointCatalog(openapi_path)
            run_dir = Path(args.run_dir)
            run_dir.mkdir(parents=True, exist_ok=True)
            triage_results = run_triage(
                requirements, client, config_path.parent / "prompts" / "triage.md",
                run_dir, args.ignore_hint,
            )
            selected = (
                {item.strip() for item in args.only.split(",") if item.strip()}
                if args.only else None
            )
            generation_report = generate_cases(
                requirements, triage_results, catalog, client, run_dir, selected,
                config_path.parent / "prompts" / "boundary_partition.md",
                force=args.force,
            )
            validation_report = validate_run(requirements, triage_results, catalog, run_dir)
            dedup_report = deduplicate_run(run_dir, requirements)
            materialization_report = materialize_run(run_dir)
            execution_report = execute_run(
                run_dir, config["sut"]["base_url"], catalog,
                float(config.get("sut", {}).get("timeout_seconds", 10)),
            )
            export_report = export_run(
                run_dir, requirements, client.model,
                config.get("export", {}).get("csv_delimiter", ","),
            )
            metrics_report = compute_metrics(
                run_dir,
                Path(config["paths"]["reference"])
                if Path(config["paths"]["reference"]).is_absolute()
                else config_path.parent / config["paths"]["reference"],
            )
            report = {
                "run_id": run_dir.name,
                "stages": {
                    "triage": {"requirement_count": len(triage_results)},
                    "generation": generation_report,
                    "validation": validation_report,
                    "deduplication": dedup_report,
                    "materialization": materialization_report,
                    "export": export_report,
                    "execution": execution_report,
                    "metrics": metrics_report,
                },
            }
            (run_dir / "all_report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            has_failures = (
                bool(generation_report["failures"])
                or bool(validation_report["rejected_case_count"])
                or bool(materialization_report["failed_case_count"])
                or bool(execution_report["status_counts"].get("FAIL", 0))
                or bool(execution_report["status_counts"].get("ERROR", 0))
            )
            print(f"Pipeline termine : voir {run_dir / 'all_report.json'}")
            return 1 if has_failures else 0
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
