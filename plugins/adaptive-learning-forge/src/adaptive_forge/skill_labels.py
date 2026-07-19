from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .compiler import _write_checksums
from .preparation import (canonical_sha256, immutable_copy, commit_immutable_copy, inference_metadata,
                          read_jsonl, text_sha256, write_json, write_jsonl,
                          write_nested_checksums)


LABEL_SCHEMA_VERSION = "adaptive-skill-label:v1"
LABEL_STAGE_VERSION = "adaptive-label-review:v1"
MINIMUM_CONFIDENCE = .90
LABEL_POLICY = {"single_line": True, "minimum_characters": 3,
                "maximum_characters": 120, "sentence_case": True,
                "observable_verb": True, "preserve_conditions": True}


def _valid_label(value: object) -> bool:
    return (isinstance(value, str) and 3 <= len(value) <= 120 and "\n" not in value
            and value.isprintable() and value == value.strip()
            and bool(re.match(r"^[A-Z][A-Za-z'-]*\b", value)))


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


class SkillLabelReviewer:
    """Review all learner-facing labels while preserving semantic skill records."""

    def review(self, release: str | Path, output: str | Path, inference, *,
               max_workers: int = 4) -> dict:
        if not 1 <= max_workers <= 32:
            raise ValueError("max_workers must be between 1 and 32")
        source, destination = immutable_copy(release, output)
        skills = sorted(read_jsonl(source / "graph/skills.jsonl"), key=lambda row: row["id"])
        manifest = __import__("json").loads(
            (source / "release_manifest.json").read_text(encoding="utf-8"))
        evidence = {row["id"]: row for row in read_jsonl(source / "graph/evidence.jsonl")}
        feedback_path = source / "audit/preparation_feedback.jsonl"
        feedback = read_jsonl(feedback_path) if feedback_path.is_file() else []

        def review_one(skill: dict) -> tuple[dict | None, dict]:
            evidence_ids = sorted(skill.get("evidence_ids", []))
            payload = {"skill_id": skill["id"], "source_statement": skill["statement"],
                       "evidence_records": [evidence[row] for row in evidence_ids if row in evidence],
                       "remediation_feedback": [row for row in feedback
                                                if row.get("family") == "skill_labels"
                                                and row.get("record_id") == skill["id"]],
                       "policy": LABEL_POLICY}
            generation = inference.infer("skill-label", payload, role="worker")
            verification = inference.infer("skill-label-review", {
                **payload, "proposed_label": generation.get("display_label")}, role="judge")
            selected = generation.get("display_label")
            adjudication = None
            confidence = float(verification.get("confidence", 0) or 0)
            if verification.get("decision") == "correct":
                selected = verification.get("corrected_label")
            if (verification.get("decision") != "accept" or confidence < MINIMUM_CONFIDENCE
                    or verification.get("critical_error", False) or not _valid_label(selected)):
                adjudication = inference.infer("skill-label-adjudication", {
                    **payload, "generation": generation, "verification": verification},
                    role="adjudicator")
                selected = adjudication.get("display_label")
                confidence = float(adjudication.get("confidence", 0) or 0)
            if adjudication is None:
                accepted = (_valid_label(selected) and confidence >= MINIMUM_CONFIDENCE
                            and verification.get("decision") == "accept"
                            and not verification.get("critical_error", False))
            else:
                accepted = (_valid_label(selected) and confidence >= MINIMUM_CONFIDENCE
                            and adjudication.get("decision") in {
                                "accept_generation", "accept_verification", "replace"}
                            and not adjudication.get("critical_error", False))
            audit = {"skill_id": skill["id"], "generation": generation,
                     "verification": verification, "adjudication": adjudication,
                     "accepted": bool(accepted)}
            if not accepted:
                return None, audit
            record = {
                "schema_version": LABEL_SCHEMA_VERSION,
                "skill_id": skill["id"],
                "source_statement": skill["statement"],
                "source_statement_sha256": text_sha256(skill["statement"]),
                "display_label": selected,
                "evidence_ids": evidence_ids,
                "generation": {**inference_metadata(inference, "worker"), "result": generation},
                "verification": {**inference_metadata(inference, "judge"), "result": verification},
                "adjudication": ({**inference_metadata(inference, "adjudicator"),
                                  "result": adjudication} if adjudication else None),
                "confidence": confidence,
                "verification_method": "independent-model-review",
                "review_status": "accepted",
            }
            return record, audit

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(review_one, skills))
        labels = [record for record, _ in results if record]
        audits = [audit for _, audit in results]

        by_normalized: dict[str, list[dict]] = {}
        for label in labels:
            by_normalized.setdefault(_normalized(label["display_label"]), []).append(label)
        for group in [rows for rows in by_normalized.values() if len(rows) > 1]:
            conflict = [{"skill_id": row["skill_id"],
                         "display_label": row["display_label"]} for row in group]
            for label in group:
                result = inference.infer("skill-label-adjudication", {
                    "skill_id": label["skill_id"],
                    "source_statement": label["source_statement"],
                    "generation": label["generation"]["result"],
                    "verification": label["verification"]["result"],
                    "duplicate_label_conflict": conflict}, role="adjudicator")
                selected = result.get("display_label")
                confidence = float(result.get("confidence", 0) or 0)
                if (_valid_label(selected) and confidence >= MINIMUM_CONFIDENCE
                        and result.get("decision") in {
                            "accept_generation", "accept_verification", "replace"}
                        and not result.get("critical_error", False)):
                    label["display_label"] = selected
                    label["confidence"] = confidence
                    label["adjudication"] = {
                        **inference_metadata(inference, "adjudicator"), "result": result}
                    audit = next(row for row in audits
                                 if row["skill_id"] == label["skill_id"])
                    audit["adjudication"] = result
        final_groups: dict[str, list[dict]] = {}
        for label in labels:
            final_groups.setdefault(_normalized(label["display_label"]), []).append(label)
        duplicate_ids = {row["skill_id"] for group in final_groups.values() if len(group) > 1
                         for row in group}
        if duplicate_ids:
            labels = [row for row in labels if row["skill_id"] not in duplicate_ids]
            for audit in audits:
                if audit["skill_id"] in duplicate_ids:
                    audit["accepted"] = False
                    audit["terminal_reason"] = "duplicate_normalized_label"

        accepted_ids = {row["skill_id"] for row in labels}
        unresolved = sorted(row["id"] for row in skills if row["id"] not in accepted_ids)
        complete = not unresolved and len(labels) == len(skills)
        bundle = destination / "catalog/skill-labels-v1"
        write_jsonl(bundle / "labels.jsonl", labels, key="skill_id")
        report = {"schema_version": "adaptive-label-review-report:v1", "complete": complete,
                  "population_size": len(skills), "accepted": len(labels),
                  "unresolved": unresolved}
        write_json(bundle / "review-report.json", report)
        stage_fingerprint = canonical_sha256({
            "stage": LABEL_STAGE_VERSION,
            "build_fingerprint": manifest.get("build_fingerprint"),
            "source_skills_sha256": canonical_sha256(skills),
            "source_evidence_sha256": canonical_sha256(evidence),
            "label_policy_sha256": canonical_sha256(LABEL_POLICY),
            "label_schema_sha256": text_sha256((Path(__file__).resolve().parents[2]
                / "schemas/reviewed-skill-label.schema.json").read_text(encoding="utf-8")),
            "inference": inference.release_identity(),
        })
        write_json(bundle / "manifest.json", {
            "schema_version": "adaptive-label-bundle-manifest:v1",
            "stage_version": LABEL_STAGE_VERSION,
            "stage_fingerprint": stage_fingerprint,
            "source_build_fingerprint": manifest.get("build_fingerprint"),
            "counts": {"serving_skills": len(skills), "accepted_labels": len(labels),
                       "unresolved_labels": len(unresolved)},
        })
        write_jsonl(destination / "audit/skill_label_reviews.jsonl", audits, key="skill_id")
        write_nested_checksums(bundle)
        _write_checksums(destination)
        final_destination = commit_immutable_copy(destination, output)
        return {**report, "release": str(final_destination),
                "stage_fingerprint": stage_fingerprint}
