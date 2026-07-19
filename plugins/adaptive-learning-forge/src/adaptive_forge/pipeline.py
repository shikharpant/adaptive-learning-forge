from __future__ import annotations

import hashlib
import json
import fcntl
import os
import shutil
import time
from pathlib import Path

from .compiler import AdaptiveCourseCompiler, _write_json, _write_jsonl, _write_checksums
from .licensing import SourceInventory
from .packager import PluginPackager
from .qualification import QualificationRunner
from .remediation import RemediationRunner
from .validation import ReleaseValidator
from .skill_labels import SkillLabelReviewer
from .scoring_contracts import ScoringContractQualifier


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    if path.is_file():
        digest.update(path.read_bytes())
    else:
        for item in sorted(value for value in path.rglob("*") if value.is_file()):
            digest.update(item.relative_to(path).as_posix().encode())
            digest.update(item.read_bytes())
    return digest.hexdigest()


class ProductionPipeline:
    """Hash-gated curriculum-to-plugin orchestration with bounded remediation."""

    @staticmethod
    def _validate_stage_manifest(value: dict) -> None:
        try:
            import jsonschema
            schema_path = Path(__file__).resolve().parents[2] / "schemas/stage-manifest.schema.json"
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            jsonschema.Draft202012Validator(schema).validate(value)
        except ImportError as exc:
            raise RuntimeError("jsonschema is required for stage-manifest validation") from exc
        except (OSError, json.JSONDecodeError, jsonschema.ValidationError) as exc:
            raise ValueError(f"invalid stage manifest: {exc}") from exc

    def _resume(self, workspace: Path, name: str, *, inputs: dict, output: Path) -> dict:
        path = workspace / "stage_manifests" / f"{name}.json"
        if not path.is_file():
            raise ValueError(f"stage {name} exists without its manifest; use a fresh workspace")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        self._validate_stage_manifest(manifest)
        if manifest.get("inputs") != inputs:
            raise ValueError(f"stage {name} inputs changed; use a fresh workspace")
        if manifest.get("output_sha256") != _fingerprint(output):
            raise ValueError(f"stage {name} output checksum changed; use a fresh workspace")
        return manifest.get("details", {})

    def _record(self, workspace: Path, name: str, *, inputs: dict, output: Path,
                started: float, details: dict) -> None:
        manifest = {
            "schema_version": "adaptive-stage-manifest:v1", "stage": name,
            "inputs": inputs, "output": str(output), "output_sha256": _fingerprint(output),
            "elapsed_seconds": round(time.monotonic() - started, 3), "details": details,
        }
        self._validate_stage_manifest(manifest)
        _write_json(workspace / "stage_manifests" / f"{name}.json", manifest)

    @staticmethod
    def _fresh_stage(target: Path, operation):
        temporary = target.parent / f".{target.name}.tmp"
        if temporary.exists(): shutil.rmtree(temporary)
        try:
            result = operation(temporary)
            temporary.rename(target)
            return result
        except Exception:
            if temporary.exists(): shutil.rmtree(temporary)
            raise

    @staticmethod
    def _write_immutable_json(path: Path, value: dict, *, label: str) -> None:
        """Create workspace metadata once and reject changed resume inputs.

        These files are part of the audit trail.  Rewriting them before stage
        resume validation would make a failed resume appear to describe the new
        input even though all immutable stage outputs still describe the old
        one.
        """
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"existing {label} is unreadable; use a fresh workspace") from exc
            if existing != value:
                raise ValueError(f"{label} changed; use a fresh workspace")
            return
        _write_json(path, value)

    @staticmethod
    def _preparation_failure_release(source: Path, output: Path, *, family: str,
                                     proposals: list[dict]) -> dict:
        """Adapt preparation failures to the shared immutable remediation seam."""
        shutil.copytree(source, output)
        rows = [{"family": family, "proposal": proposal,
                 "decision": {"decision": "reject", "confidence": 1.0,
                              "rationale": "preparation stage did not accept this record",
                              "replacement": None, "critical_error": True},
                 "evidence_ids": sorted(set(proposal.get("source_evidence_ids", [])
                                            or proposal.get("evidence_ids", []))),
                 "context": {}, "agrees": False, "critical_error": True}
                for proposal in proposals]
        _write_jsonl(output / "audit/sol_high_qualification.jsonl", rows)
        _write_checksums(output)
        return {"family": family, "failures": len(rows)}

    def run(self, spec, workspace: str | Path, inference, *, max_rounds: int = 3,
            package_output: str | Path | None = None,
            allow_development_inference: bool = False) -> dict:
        workspace = Path(workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        lock_path = workspace / ".adaptive-forge.lock"
        lock = lock_path.open("a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("another Adaptive Learning Forge run is active in this workspace") from exc
            lock.seek(0); lock.truncate(); lock.write(str(os.getpid())); lock.flush()
            return self._run(spec, workspace, inference, max_rounds=max_rounds,
                             package_output=package_output,
                             allow_development_inference=allow_development_inference)
        finally:
            try: fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            finally: lock.close()

    def _run(self, spec, workspace: Path, inference, *, max_rounds: int = 3,
             package_output: str | Path | None = None,
             allow_development_inference: bool = False) -> dict:
        self._write_immutable_json(workspace / "adaptive-project.json", spec.to_dict(),
                                   label="project specification")
        inventory = SourceInventory().inspect(spec.sources)
        self._write_immutable_json(workspace / "source_inventory.json", inventory.to_dict(),
                                   label="source inventory")
        if not inventory.production_release_allowed:
            raise ValueError("production source licensing gate requires a checksum-verified licence snapshot")
        input_hash = hashlib.sha256(json.dumps(spec.to_dict(), sort_keys=True).encode()).hexdigest()
        inventory_hash = hashlib.sha256(json.dumps(inventory.to_dict(), sort_keys=True).encode()).hexdigest()
        inference_identity = (inference.release_identity() if hasattr(inference, "release_identity")
                              else {"provider": type(inference).__name__, "production_capable": False,
                                    "policy_version": getattr(inference, "policy_version", "unknown")})
        development_simulation = not inference_identity.get("production_capable", False)
        if development_simulation and not allow_development_inference:
            raise ValueError("production run requires Codex inference; fixture inference is development-only")
        inference_policy = hashlib.sha256(json.dumps(inference_identity, sort_keys=True).encode()).hexdigest()

        draft = workspace / "releases" / "draft-r0"
        build_inputs = {"project_sha256": input_hash, "source_inventory_sha256": inventory_hash,
                        "compiler_schema": "adaptive-compiler:v10",
                        "inference_policy": inference_policy}
        if not draft.exists():
            started = time.monotonic()
            def compile_checked(path):
                result = AdaptiveCourseCompiler().compile(spec, path, inference)
                built_inventory = json.loads((path / "audit/source_inventory.json").read_text(encoding="utf-8"))
                if built_inventory != inventory.to_dict():
                    raise ValueError("source inventory changed during compilation; use a fresh workspace")
                return result
            result = self._fresh_stage(draft, compile_checked)
            self._record(workspace, "build-r0", inputs=build_inputs, output=draft,
                         started=started, details=result.metrics)
        else:
            self._resume(workspace, "build-r0", inputs=build_inputs, output=draft)
        current = draft
        validation = ReleaseValidator().validate(current)
        prequalification_remediation = None
        remediation_offset = 0
        if not validation["valid"]:
            error_codes = {row.get("code") for row in validation.get("errors", [])}
            repairable_coverage = (bool(error_codes)
                                   and error_codes <= {"insufficient_practice_items"}
                                   and max_rounds >= 1)
            if repairable_coverage:
                remediated = workspace / "releases" / "remediated-r1"
                coverage_inputs = {"release_sha256": _fingerprint(current),
                    "remediation_policy": "atomic-linked-repair:v8",
                    "purpose": "prequalification-assessment-coverage",
                    "inference_policy": inference_policy}
                if not remediated.exists():
                    started = time.monotonic()
                    prequalification_remediation = self._fresh_stage(
                        remediated, lambda path: RemediationRunner().remediate(
                            current, path, inference, round_number=1))
                    self._record(workspace, "remediate-r1", inputs=coverage_inputs,
                        output=remediated, started=started,
                        details=prequalification_remediation)
                else:
                    prequalification_remediation = self._resume(
                        workspace, "remediate-r1", inputs=coverage_inputs,
                        output=remediated)
                current = remediated
                remediation_offset = 1
                validation = ReleaseValidator().validate(current)
            if validation["valid"]:
                pass
            else:
                residual = {"schema_version": "adaptive-residual-queue:v1", "qualified": False,
                            "stage": ("draft-coverage-remediation" if repairable_coverage
                                      else "draft-validation"), "rounds": [],
                            "prequalification_remediation": prequalification_remediation,
                            "last_release": str(current), "validation": validation}
                _write_json(workspace / "residual_review.json", residual)
                return residual

        history = []
        qualified_release = None
        remaining_remediation_rounds = max_rounds - remediation_offset
        for round_number in range(remaining_remediation_rounds + 1):
            labelled = workspace / "releases" / f"labelled-r{round_number}"
            label_inputs = {"release_sha256": _fingerprint(current),
                            "label_policy": "adaptive-label-review:v1",
                            "inference_policy": inference_policy}
            if not labelled.exists():
                started = time.monotonic()
                label_report = self._fresh_stage(
                    labelled, lambda path: SkillLabelReviewer().review(current, path, inference))
                label_report["release"] = str(labelled)
                self._record(workspace, f"review-labels-r{round_number}", inputs=label_inputs,
                             output=labelled, started=started, details=label_report)
            else:
                label_report = self._resume(workspace, f"review-labels-r{round_number}",
                                            inputs=label_inputs, output=labelled)
            if not label_report.get("complete"):
                history.append({"round": round_number, "skill_labels": label_report})
                if round_number == remaining_remediation_rounds:
                    residual = {"schema_version": "adaptive-residual-queue:v1",
                                "qualified": False, "stage": "skill-label-review",
                                "rounds": history, "last_release": str(labelled),
                                "preparation": label_report,
                                "validation": ReleaseValidator().validate(current)}
                    _write_json(workspace / "residual_review.json", residual)
                    return residual
                review_rows = [json.loads(line) for line in
                               (labelled / "audit/skill_label_reviews.jsonl").read_text().splitlines()
                               if line.strip()]
                proposals = [{"skill_id": row["skill_id"]} for row in review_rows
                             if not row.get("accepted")]
                failed = workspace / "releases" / f"preparation-failed-r{round_number}"
                failed_inputs = {"release_sha256": _fingerprint(labelled),
                                 "family": "skill_labels"}
                if not failed.exists():
                    started = time.monotonic()
                    failure_report = self._fresh_stage(failed, lambda path:
                        self._preparation_failure_release(
                            labelled, path, family="skill_labels", proposals=proposals))
                    self._record(workspace, f"preparation-failed-r{round_number}",
                                 inputs=failed_inputs, output=failed, started=started,
                                 details=failure_report)
                remediation_number = remediation_offset + round_number + 1
                remediated = workspace / "releases" / f"remediated-r{remediation_number}"
                remediation_inputs = {"release_sha256": _fingerprint(failed),
                    "remediation_policy": "adaptive-preparation-remediation:v1",
                    "family": "skill_labels", "inference_policy": inference_policy}
                if not remediated.exists():
                    started = time.monotonic()
                    remediation = self._fresh_stage(remediated, lambda path:
                        RemediationRunner().remediate(
                            failed, path, inference, round_number=remediation_number))
                    self._record(workspace, f"remediate-r{remediation_number}",
                                 inputs=remediation_inputs, output=remediated,
                                 started=started, details=remediation)
                else:
                    remediation = self._resume(workspace, f"remediate-r{remediation_number}",
                                               inputs=remediation_inputs, output=remediated)
                history[-1]["remediation"] = remediation
                current = remediated
                continue

            prepared = workspace / "releases" / f"prepared-r{round_number}"
            contract_inputs = {"release_sha256": _fingerprint(labelled),
                               "contract_policy": "adaptive-contract-qualification:v1",
                               "inference_policy": inference_policy}
            if not prepared.exists():
                started = time.monotonic()
                contract_report = self._fresh_stage(
                    prepared, lambda path: ScoringContractQualifier().qualify(
                        labelled, path, inference))
                contract_report["release"] = str(prepared)
                self._record(workspace, f"qualify-contracts-r{round_number}",
                             inputs=contract_inputs, output=prepared,
                             started=started, details=contract_report)
            else:
                contract_report = self._resume(
                    workspace, f"qualify-contracts-r{round_number}",
                    inputs=contract_inputs, output=prepared)
            if not contract_report.get("qualified"):
                history.append({"round": round_number, "skill_labels": label_report,
                                "scoring_contracts": contract_report})
                if round_number == remaining_remediation_rounds:
                    residual = {"schema_version": "adaptive-residual-queue:v1",
                                "qualified": False,
                                "stage": "scoring-contract-qualification",
                                "rounds": history, "last_release": str(prepared),
                                "preparation": contract_report,
                                "validation": ReleaseValidator().validate(prepared)}
                    _write_json(workspace / "residual_review.json", residual)
                    return residual
                exclusions = [json.loads(line) for line in
                              (prepared / "contracts/scoring-contracts-v1/exclusions.jsonl")
                              .read_text().splitlines() if line.strip()]
                prior_feedback_path = current / "audit/preparation_feedback.jsonl"
                prior_feedback = ([json.loads(line) for line in
                                   prior_feedback_path.read_text().splitlines() if line.strip()]
                                  if prior_feedback_path.is_file() else [])
                repeated = {row.get("record_id") for row in prior_feedback
                            if row.get("family") == "scoring_contracts"}
                preparation_family = ("assessment_items" if repeated &
                                      {row.get("item_id") for row in exclusions}
                                      else "scoring_contracts")
                if preparation_family == "assessment_items":
                    nodes = {row["id"]: row for row in
                             [json.loads(line) for line in
                              prepared.joinpath("graph/nodes.jsonl").read_text().splitlines()
                              if line.strip()]}
                    specs = {row["item_id"]: row for row in
                             [json.loads(line) for line in prepared.joinpath(
                                 "psychometrics/scoring_specs.jsonl").read_text().splitlines()
                              if line.strip()]}
                    proposals = [{**specs[row["item_id"]], "item_id": row["item_id"],
                                  "prompt": nodes[row["item_id"]]["prompt"], "confidence": 1.0,
                                  "evidence_ids": row.get("source_evidence_ids", [])}
                                 for row in exclusions]
                else:
                    proposals = exclusions
                failed = workspace / "releases" / f"preparation-failed-r{round_number}"
                failed_inputs = {"release_sha256": _fingerprint(prepared),
                                 "family": preparation_family}
                if not failed.exists():
                    started = time.monotonic()
                    failure_report = self._fresh_stage(failed, lambda path:
                        self._preparation_failure_release(
                            prepared, path, family=preparation_family,
                            proposals=proposals))
                    self._record(workspace, f"preparation-failed-r{round_number}",
                                 inputs=failed_inputs, output=failed, started=started,
                                 details=failure_report)
                else:
                    self._resume(workspace, f"preparation-failed-r{round_number}",
                                 inputs=failed_inputs, output=failed)
                remediation_number = remediation_offset + round_number + 1
                remediated = workspace / "releases" / f"remediated-r{remediation_number}"
                remediation_inputs = {"release_sha256": _fingerprint(failed),
                    "remediation_policy": "adaptive-preparation-remediation:v1",
                    "family": preparation_family, "inference_policy": inference_policy}
                if not remediated.exists():
                    started = time.monotonic()
                    remediation = self._fresh_stage(remediated, lambda path:
                        RemediationRunner().remediate(
                            failed, path, inference, round_number=remediation_number))
                    self._record(workspace, f"remediate-r{remediation_number}",
                                 inputs=remediation_inputs, output=remediated,
                                 started=started, details=remediation)
                else:
                    remediation = self._resume(workspace, f"remediate-r{remediation_number}",
                                               inputs=remediation_inputs, output=remediated)
                history[-1]["remediation"] = remediation
                current = remediated
                continue

            qualification = workspace / "releases" / f"qualified-r{round_number}"
            qualification_inputs = {"release_sha256": _fingerprint(prepared),
                                    "qualification_policy": "sol-high-six-family-blind-audit:v6",
                                    "inference_policy": inference_policy}
            if not qualification.exists():
                started = time.monotonic()
                report = self._fresh_stage(qualification, lambda path: QualificationRunner().qualify(prepared, path, inference))
                self._record(workspace, f"qualify-r{round_number}",
                    inputs=qualification_inputs, output=qualification,
                    started=started, details=report)
            else:
                self._resume(workspace, f"qualify-r{round_number}",
                             inputs=qualification_inputs, output=qualification)
                report = json.loads((qualification / "audit/model_qualification_report.json").read_text())
            history.append({"round": round_number, "skill_labels": label_report,
                            "scoring_contracts": contract_report,
                            "qualification": report})
            if report["qualified"] or (development_simulation and report.get("audit_passed")):
                qualified_release = qualification
                break
            if round_number == remaining_remediation_rounds:
                break
            remediation_number = remediation_offset + round_number + 1
            remediated = workspace / "releases" / f"remediated-r{remediation_number}"
            remediation_inputs = {"qualification_sha256": _fingerprint(qualification),
                    "remediation_policy": "atomic-linked-repair:v9",
                                  "inference_policy": inference_policy}
            if not remediated.exists():
                started = time.monotonic()
                remediation = self._fresh_stage(remediated, lambda path: RemediationRunner().remediate(
                    qualification, path, inference, round_number=remediation_number))
                self._record(workspace, f"remediate-r{remediation_number}",
                    inputs=remediation_inputs, output=remediated,
                    started=started, details=remediation)
            else:
                remediation = self._resume(workspace, f"remediate-r{remediation_number}",
                    inputs=remediation_inputs, output=remediated)
            history[-1]["remediation"] = remediation
            if not remediation.get("changed") or remediation["changed"] / max(1, remediation.get("input_failures", 0)) < .02:
                current = remediated
                break
            validation = ReleaseValidator().validate(remediated)
            history[-1]["remediation_validation"] = validation
            if not validation["valid"]:
                # A semantic repair may be rejected or remain unresolved.  Preserve
                # the immutable attempt and return a residual queue instead of
                # promoting an invalid serving release or aborting without an audit
                # artifact.
                current = remediated
                break
            current = remediated

        if not qualified_release:
            residual = {"schema_version": "adaptive-residual-queue:v1", "qualified": False,
                        "rounds": history,
                        "prequalification_remediation": prequalification_remediation,
                        "last_release": str(current)}
            residual["validation"] = ReleaseValidator().validate(current)
            _write_json(workspace / "residual_review.json", residual)
            return residual

        validation = ReleaseValidator().validate(qualified_release)
        if not validation["valid"]:
            raise ValueError(f"qualified release validation failed: {validation['errors']}")
        destination = Path(package_output) if package_output else workspace / "packages"
        plugin = destination / f"{spec.project_id}-adaptive-tutor"
        package_inputs = {"release_sha256": _fingerprint(qualified_release),
                          "packager_schema": "adaptive-plugin:v5", "runtime_protocol": "v5"}
        if plugin.exists():
            self._resume(workspace, "package", inputs=package_inputs, output=plugin)
        else:
            started = time.monotonic()
            plugin = PluginPackager().package(qualified_release, destination,
                                              allow_draft=development_simulation)
            self._record(workspace, "package", inputs=package_inputs,
                         output=plugin, started=started, details={"plugin": str(plugin)})
        report = {"schema_version": "adaptive-production-run:v1",
                  "qualified": not development_simulation,
                  "development_simulation": development_simulation,
                  "development_audit_passed": True,
                  "prequalification_remediation": prequalification_remediation,
                  "release": str(qualified_release), "plugin": str(plugin), "rounds": history,
                  "validation": validation}
        _write_json(workspace / "production_report.json", report)
        return report
