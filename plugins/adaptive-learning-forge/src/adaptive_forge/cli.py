from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path

from .compiler import AdaptiveCourseCompiler
from .downloads import download_bytes, download_learning_source
from .inference import CodexInference, FixtureInference
from .licensing import SourceInventory
from .packager import PluginPackager
from .project import ProjectSpec
from .qualification import QualificationRunner
from .remediation import RemediationRunner
from .pipeline import ProductionPipeline
from .validation import ReleaseValidator
from .skill_labels import SkillLabelReviewer
from .scoring_contracts import ScoringContractQualifier


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def cmd_init(args) -> int:
    output = Path(args.output)
    if output.exists():
        raise ValueError(f"project file already exists: {output}")
    parsed = urllib.parse.urlparse(args.material)
    sources = []
    if parsed.scheme in {"http", "https"}:
        source_dir = output.parent / "sources"; source_dir.mkdir(parents=True, exist_ok=True)
        destination = download_learning_source(args.material, source_dir,
                                               maximum_bytes=100 * 1024 * 1024)
        sources.append({"path": str(destination.resolve()), "url": args.material, "license": args.license})
    else:
        material = Path(args.material).expanduser().resolve()
        supported = {".html", ".htm", ".xhtml", ".epub", ".pdf", ".docx", ".md", ".markdown", ".txt"}
        paths = sorted(path for path in material.rglob("*") if path.is_file() and path.suffix.lower() in supported) if material.is_dir() else [material]
        if not paths: raise ValueError("material directory contains no supported learning files")
        sources.extend({"path": str(path), "license": args.license} for path in paths)
    if args.license_evidence:
        evidence_url = urllib.parse.urlparse(args.license_evidence)
        if evidence_url.scheme in {"http", "https"}:
            license_dir = output.parent / "licenses"; license_dir.mkdir(parents=True, exist_ok=True)
            snapshot = license_dir / "source-license.html"
            license_payload, _, _ = download_bytes(args.license_evidence,
                                                    maximum_bytes=2 * 1024 * 1024)
            snapshot.write_bytes(license_payload)
            snapshot_path = str(snapshot.resolve())
        else:
            snapshot_path = str(Path(args.license_evidence).expanduser().resolve())
        for source in sources:
            source["license_evidence"] = args.license_evidence
            source["license_evidence_snapshot"] = snapshot_path
    spec = ProjectSpec.from_dict({
        "schema_version": "adaptive-project:v1", "project_id": args.project_id,
        "title": args.title, "subject": args.subject, "audience": args.audience,
        "language": "en", "sources": sources,
    })
    write_json(output, spec.to_dict())
    print(output)
    return 0


def cmd_inventory(args) -> int:
    spec = ProjectSpec.load(args.project)
    report = SourceInventory().inspect(spec.sources).to_dict()
    if args.output: write_json(Path(args.output), report)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["production_release_allowed"] else 2


def cmd_build(args) -> int:
    spec = ProjectSpec.load(args.project)
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    result = AdaptiveCourseCompiler().compile(spec, args.output, inference)
    print(json.dumps({"release": str(result.path), "status": result.status,
                      "metrics": result.metrics}, indent=2, sort_keys=True))
    return 0


def cmd_package(args) -> int:
    plugin = PluginPackager().package(args.release, args.output, allow_draft=args.allow_draft)
    print(plugin)
    return 0


def cmd_qualify(args) -> int:
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    report = QualificationRunner().qualify(args.release, args.output, inference)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["qualified"] else 1


def cmd_review_labels(args) -> int:
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    report = SkillLabelReviewer().review(args.release, args.output, inference,
                                         max_workers=args.workers)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["complete"] else 1


def cmd_qualify_contracts(args) -> int:
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    report = ScoringContractQualifier().qualify(args.release, args.output, inference,
                                                 max_workers=args.workers)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["qualified"] else 1


def cmd_validate(args) -> int:
    report = ReleaseValidator().validate(args.release)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["valid"] else 1


def cmd_remediate(args) -> int:
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    report = RemediationRunner().remediate(args.release, args.output, inference,
                                            round_number=args.round)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["unresolved"] == 0 else 1


def cmd_run(args) -> int:
    spec = ProjectSpec.load(args.project)
    inference = FixtureInference() if args.fixture else CodexInference(args.cache)
    report = ProductionPipeline().run(spec, args.workspace, inference,
        max_rounds=args.max_remediation_rounds, package_output=args.package_output,
        allow_development_inference=args.fixture)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["qualified"] else 1


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="adaptive-forge")
    sub = result.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init"); init.set_defaults(func=cmd_init)
    init.add_argument("material"); init.add_argument("--output", required=True)
    init.add_argument("--project-id", required=True); init.add_argument("--title", required=True)
    init.add_argument("--subject", required=True); init.add_argument("--audience", required=True)
    init.add_argument("--license", required=True); init.add_argument("--license-evidence")
    inventory = sub.add_parser("inventory"); inventory.set_defaults(func=cmd_inventory)
    inventory.add_argument("project"); inventory.add_argument("--output")
    build = sub.add_parser("build"); build.set_defaults(func=cmd_build)
    build.add_argument("project"); build.add_argument("--output", required=True)
    build.add_argument("--cache", default=".cache/adaptive-forge"); build.add_argument("--fixture", action="store_true")
    package = sub.add_parser("package"); package.set_defaults(func=cmd_package)
    package.add_argument("release"); package.add_argument("--output", required=True)
    package.add_argument("--allow-draft", action="store_true",
                         help="development only; production packaging requires qualification")
    qualify = sub.add_parser("qualify"); qualify.set_defaults(func=cmd_qualify)
    qualify.add_argument("release"); qualify.add_argument("--output", required=True)
    qualify.add_argument("--cache", default=".cache/adaptive-forge-qualification")
    qualify.add_argument("--fixture", action="store_true")
    labels = sub.add_parser("review-labels"); labels.set_defaults(func=cmd_review_labels)
    labels.add_argument("release"); labels.add_argument("--output", required=True)
    labels.add_argument("--cache", default=".cache/adaptive-forge-labels")
    labels.add_argument("--workers", type=int, default=4)
    labels.add_argument("--fixture", action="store_true")
    contracts = sub.add_parser("qualify-contracts"); contracts.set_defaults(func=cmd_qualify_contracts)
    contracts.add_argument("release"); contracts.add_argument("--output", required=True)
    contracts.add_argument("--cache", default=".cache/adaptive-forge-contracts")
    contracts.add_argument("--workers", type=int, default=4)
    contracts.add_argument("--fixture", action="store_true")
    validate = sub.add_parser("validate"); validate.set_defaults(func=cmd_validate)
    validate.add_argument("release")
    remediate = sub.add_parser("remediate"); remediate.set_defaults(func=cmd_remediate)
    remediate.add_argument("release"); remediate.add_argument("--output", required=True)
    remediate.add_argument("--round", type=int, required=True)
    remediate.add_argument("--cache", default=".cache/adaptive-forge-remediation")
    remediate.add_argument("--fixture", action="store_true")
    run = sub.add_parser("run"); run.set_defaults(func=cmd_run)
    run.add_argument("project"); run.add_argument("--workspace", required=True)
    run.add_argument("--package-output")
    run.add_argument("--cache", default=".cache/adaptive-forge-production")
    run.add_argument("--max-remediation-rounds", type=int, default=3, choices=range(0, 4))
    run.add_argument("--fixture", action="store_true",
                     help="development simulation only; cannot create a production-qualified package")
    return result


def main(argv=None) -> int:
    try:
        args = parser().parse_args(argv)
        return args.func(args)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"adaptive-forge: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
