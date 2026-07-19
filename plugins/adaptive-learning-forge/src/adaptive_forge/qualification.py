from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping
import hashlib
import json
import shutil
from pathlib import Path
from .compiler import _accepted, _candidate_skills, _write_checksums
from .evidence import nested_evidence_ids


@dataclass(frozen=True)
class QualificationPolicy:
    minimum_agreement: float = 0.98
    audit_size: int = 200

    def evaluate_family(self, family: str, audit_rows: Iterable[Mapping], *, population_size: int) -> dict:
        rows = [dict(row) for row in audit_rows]
        expected = min(self.audit_size, population_size)
        agreement = sum(bool(row.get("agrees")) for row in rows) / len(rows) if rows else 1.0
        critical = sum(bool(row.get("critical_error")) for row in rows)
        authoritative_rejections = sum(not bool(row.get("agrees")) for row in rows)
        # The 98% threshold measures family quality.  A known Sol-high rejection
        # still has to be repaired; it may never remain in the serving release.
        qualified = (len(rows) == expected and critical == 0
                     and agreement >= self.minimum_agreement and authoritative_rejections == 0)
        return {
            "schema_version": "adaptive-model-qualification:v1",
            "family": family,
            "population_size": population_size,
            "sample_size": len(rows),
            "required_sample_size": expected,
            "agreement": agreement,
            "critical_errors": critical,
            "authoritative_rejections": authoritative_rejections,
            "review_authority": "sol:high",
            "qualified": qualified,
            "release_claim": "model-qualified-low-stakes" if qualified else "draft",
        }

    def sample(self, rows: Iterable[Mapping], family: str) -> list[dict]:
        values = [dict(row) for row in rows]
        def scored(row: dict):
            proposal = row.get("proposal", row)
            text = json.dumps(proposal, sort_keys=True)
            risk = int(" and " in text.lower()) + int(len(text) > 1600) + int(not row.get("evidence_ids"))
            digest = hashlib.sha256((family + text).encode()).hexdigest()
            return risk, digest
        if len(values) <= self.audit_size:
            values.sort(key=lambda row: (-scored(row)[0], scored(row)[1]))
            return values
        risk_count = self.audit_size // 2
        ranked = sorted(values, key=lambda row: (-scored(row)[0], scored(row)[1]))
        selected = ranked[:risk_count]
        selected_ids = {id(row) for row in selected}
        baseline = sorted((row for row in values if id(row) not in selected_ids),
                          key=lambda row: scored(row)[1])
        return selected + baseline[: self.audit_size - len(selected)]


class QualificationRunner:

    def qualify(self, release: str | Path, output: str | Path, inference) -> dict:
        release, output = Path(release), Path(output)
        if output.exists():
            raise ValueError(f"qualification output exists: {output}")
        from .validation import ReleaseValidator
        validation = ReleaseValidator().validate(release)
        if not validation["valid"]:
            raise ValueError(f"qualification input is invalid: {validation['errors']}")
        shutil.copytree(release, output)
        manifest_path = output / "release_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        is_v3 = manifest.get("schema_version") == "adaptive-serving-release:v3"
        families = {"skill": "skills", "mapping": "mappings",
                    "scoring_item": ("assessment_items" if is_v3 else "scoring_items"),
                    "prerequisite": "prerequisites"}
        rows = [json.loads(line) for line in (output / "audit/model_reviews.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        evidence_path = output / "graph/evidence.jsonl"
        evidence = {row["id"]: row for row in (
            json.loads(line) for line in evidence_path.read_text(encoding="utf-8").splitlines() if line.strip()
        )}
        skills = [json.loads(line) for line in
                  (output / "graph/skills.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip()]
        nodes = {row["id"]: row for row in
                 (json.loads(line) for line in
                  (output / "graph/nodes.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip())}
        q_by_item = {row["item_id"]: row for row in
                     (json.loads(line) for line in
                      (output / "qmatrix/primary_q_matrix.jsonl").read_text(
                          encoding="utf-8").splitlines() if line.strip())}
        grouped: dict[str, list[dict]] = {family: [] for family in families.values()}
        for row in rows:
            family = families.get(row.get("assertion_type"))
            if family and row.get("active", True) and _accepted(row.get("judgment", {})):
                grouped[family].append(row)
        if is_v3:
            labels = [json.loads(line) for line in
                      (output / "catalog/skill-labels-v1/labels.jsonl").read_text().splitlines()
                      if line.strip()]
            contracts = [json.loads(line) for line in
                         (output / "contracts/scoring-contracts-v1/contracts.jsonl").read_text().splitlines()
                         if line.strip()]
            grouped["skill_labels"] = [
                {"proposal": {key: row[key] for key in (
                    "schema_version", "skill_id", "source_statement",
                    "source_statement_sha256", "display_label", "evidence_ids",
                    "review_status")},
                 "evidence_ids": row.get("evidence_ids", [])} for row in labels]
            grouped["scoring_contracts"] = [
                {"proposal": {key: row[key] for key in (
                    "schema_version", "contract_key", "item_id", "skill_id",
                    "release_build_fingerprint", "item_content_sha256",
                    "primary_mapping_sha256", "evidence_ids", "evidence_sha256",
                    "contract_prompt_version", "contract_schema_version",
                    "inference_policy_sha256", "contract", "source_evidence_ids",
                    "licence", "qualification_status")},
                 "evidence_ids": row.get("source_evidence_ids", []),
                 "context": {"item": nodes[row["item_id"]],
                             "primary_mapping": q_by_item[row["item_id"]],
                             "binding_note": ("evidence_sha256 binds the canonical complete "
                                              "evidence record; excerpt_sha256 separately binds "
                                              "only the verbatim excerpt.")}}
                for row in contracts]
        policy = QualificationPolicy(); audit_rows = []; reports = []
        for family, family_rows in sorted(grouped.items()):
            results = []
            for row in policy.sample(family_rows, family):
                evidence_ids = set(row.get("evidence_ids", [])) | nested_evidence_ids(row.get("proposal", {}))
                evidence_records = [evidence[evidence_id] for evidence_id in sorted(evidence_ids)
                                    if evidence_id in evidence]
                context: dict = dict(row.get("context", {}))
                if family == "skills":
                    statement = str(row.get("proposal", {}).get("statement", ""))
                    other_skills = [skill for skill in skills
                                    if skill.get("statement") != statement]
                    context["duplicate_candidates"] = _candidate_skills(
                        statement, other_skills, limit=8)
                decision = inference.infer("qualification-audit", {
                    "family": family, "proposal": row["proposal"],
                    "objective": row.get("objective"), "evidence_records": evidence_records,
                    "context": context,
                    "instruction": "Audit blindly for evidence fidelity, atomicity, correctness, and critical errors."
                }, role="adjudicator")
                audit = {"family": family, "proposal": row["proposal"], "decision": decision,
                         "evidence_ids": sorted(evidence_ids),
                         "context": context,
                         "agrees": _accepted(decision),
                         "critical_error": bool(decision.get("critical_error", False))}
                audit_rows.append(audit); results.append(audit)
            reports.append(policy.evaluate_family(family, results, population_size=len(family_rows)))
        required = ({"skills", "skill_labels", "mappings", "assessment_items",
                     "scoring_contracts", "prerequisites"} if is_v3 else
                    {"skills", "mappings", "scoring_items", "prerequisites"})
        report_by_family = {row["family"]: row for row in reports}
        audit_passed = required.issubset(report_by_family) and all(row["qualified"] for row in reports)
        production_inference = (manifest.get("inference", {}).get("production_capable") is True
                                and manifest.get("inference", {}).get("provider") == "codex")
        qualified = audit_passed and production_inference
        report = {"schema_version": "adaptive-model-qualification-report:v1",
                  "review_authority": "sol:high", "families": reports,
                  "audit_passed": audit_passed, "production_inference": production_inference,
                  "qualified": qualified, "release_claim": "model-qualified-low-stakes" if qualified else "draft"}
        (output / "audit/sol_high_qualification.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in audit_rows), encoding="utf-8")
        (output / "audit/model_qualification_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        manifest["release_status"] = "model-qualified" if qualified else "draft"
        manifest["release_claim"] = report["release_claim"]
        manifest["model_qualification"] = report
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        _write_checksums(output)
        return report
