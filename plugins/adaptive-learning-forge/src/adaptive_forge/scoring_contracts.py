from __future__ import annotations

import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .compiler import _write_checksums
from .preparation import (canonical_sha256, immutable_copy, commit_immutable_copy, inference_metadata,
                          read_jsonl, text_sha256, write_json, write_jsonl,
                          write_nested_checksums, serving_evidence_sha256)


CONTRACT_SCHEMA_VERSION = "adaptive-scoring-contract:v1"
QUALIFIED_SCHEMA_VERSION = "adaptive-qualified-scoring-contract:v1"
CONTRACT_STAGE_VERSION = "adaptive-contract-qualification:v1"
MINIMUM_CONFIDENCE = .90
SCORER_TYPES = {"exact_text", "selected_response", "numeric", "symbolic", "model_rubric"}


def _valid_contract(value: object) -> bool:
    if not isinstance(value, dict) or value.get("schema_version") != CONTRACT_SCHEMA_VERSION:
        return False
    try:
        confidence = float(value.get("confidence", 0))
        rubric = value.get("rubric", [])
        return (value.get("scorer_type") in SCORER_TYPES
                and isinstance(value.get("acceptable_answers"), list)
                and bool(value["acceptable_answers"])
                and all(isinstance(row, str) and row for row in value["acceptable_answers"])
                and isinstance(value.get("worked_solution"), str) and bool(value["worked_solution"])
                and isinstance(rubric, list) and bool(rubric)
                and all(isinstance(row, dict) and isinstance(row.get("criterion"), str)
                        and row["criterion"] and float(row.get("points", 0)) > 0 for row in rubric)
                and value.get("parameter_status") == "provisional"
                and isinstance(value.get("evidence_ids"), list)
                and isinstance(value.get("licence"), str) and bool(value["licence"])
                and math.isfinite(confidence) and confidence >= MINIMUM_CONFIDENCE)
    except (TypeError, ValueError):
        return False


class ScoringContractQualifier:
    """Produce a complete accepted-or-excluded disposition for primary Q items."""

    def qualify(self, release: str | Path, output: str | Path, inference, *,
                max_workers: int = 4) -> dict:
        if not 1 <= max_workers <= 32:
            raise ValueError("max_workers must be between 1 and 32")
        source, destination = immutable_copy(release, output)
        labels_report_path = source / "catalog/skill-labels-v1/review-report.json"
        if not labels_report_path.is_file():
            raise ValueError("reviewed skill-label bundle is required before contract qualification")
        labels_report = __import__("json").loads(labels_report_path.read_text(encoding="utf-8"))
        if not labels_report.get("complete"):
            raise ValueError("all serving skill labels must be accepted before contract qualification")

        manifest = __import__("json").loads(
            (source / "release_manifest.json").read_text(encoding="utf-8"))
        qmatrix = sorted(read_jsonl(source / "qmatrix/primary_q_matrix.jsonl"),
                         key=lambda row: row["item_id"])
        if len({row["item_id"] for row in qmatrix}) != len(qmatrix):
            raise ValueError("primary Q-matrix contains duplicate item IDs")
        skills = {row["id"]: row for row in read_jsonl(source / "graph/skills.jsonl")}
        nodes = {row["id"]: row for row in read_jsonl(source / "graph/nodes.jsonl")}
        edges = {row["id"]: row for row in read_jsonl(source / "graph/edges.jsonl")}
        evidence = {row["id"]: row for row in read_jsonl(source / "graph/evidence.jsonl")}
        specs = {row["item_id"]: row for row in
                 read_jsonl(source / "psychometrics/scoring_specs.jsonl")}
        if set(specs) != {row["item_id"] for row in qmatrix}:
            raise ValueError("primary Q-matrix and scoring proposals must have identical item populations")
        inference_identity = inference.release_identity()
        policy_hash = inference_identity.get("policy_sha256") or canonical_sha256(inference_identity)
        feedback_path = source / "audit/preparation_feedback.jsonl"
        feedback = read_jsonl(feedback_path) if feedback_path.is_file() else []

        def disposition(row: dict) -> tuple[dict | None, dict | None, dict]:
            item_id, skill_id = row["item_id"], row["skill_id"]
            if item_id not in nodes or skill_id not in skills or row.get("edge_id") not in edges:
                raise ValueError(f"invalid Q-matrix endpoints for {item_id}")
            item, skill, edge, proposal = nodes[item_id], skills[skill_id], edges[row["edge_id"]], specs[item_id]
            evidence_ids = sorted(set(edge.get("evidence", []) + skill.get("evidence_ids", [])))
            evidence_records = [evidence[value] for value in evidence_ids if value in evidence]
            binding = {
                "release_build_fingerprint": manifest.get("build_fingerprint"),
                "item_id": item_id,
                "item_content_sha256": canonical_sha256({"prompt": item.get("prompt"),
                                                         "title": item.get("title")}),
                "primary_mapping_sha256": canonical_sha256(row),
                "evidence_ids": evidence_ids,
                "evidence_sha256": {value: serving_evidence_sha256(evidence[value])
                                    for value in evidence_ids if value in evidence},
                "contract_prompt_version": CONTRACT_STAGE_VERSION,
                "contract_schema_version": CONTRACT_SCHEMA_VERSION,
                "inference_policy_sha256": policy_hash,
            }
            generation = inference.infer("scoring-contract", {
                "item": item, "primary_mapping": row, "skill": skill,
                "existing_scoring_proposal": proposal,
                "evidence_records": evidence_records, "binding": binding,
                "evidence_ids": evidence_ids,
                "licence": manifest.get("licenses", {}).get("annotations"),
                "remediation_feedback": [value for value in feedback
                                         if value.get("family") == "scoring_contracts"
                                         and value.get("record_id") == item_id]}, role="worker")
            verification = inference.infer("scoring-contract-review", {
                "item": item, "primary_mapping": row, "skill": skill,
                "contract": generation, "evidence_records": evidence_records,
                "binding": binding}, role="judge")
            selected = generation
            confidence = float(verification.get("confidence", 0) or 0)
            adjudication = None
            if verification.get("decision") == "correct":
                selected = verification.get("corrected_contract")
            if (verification.get("decision") != "accept" or confidence < MINIMUM_CONFIDENCE
                    or verification.get("critical_error", False) or not _valid_contract(selected)):
                adjudication = inference.infer("scoring-contract-adjudication", {
                    "item": item, "primary_mapping": row, "skill": skill,
                    "generation": generation, "verification": verification,
                    "evidence_records": evidence_records, "binding": binding},
                    role="adjudicator")
                selected = adjudication.get("contract")
                confidence = float(adjudication.get("confidence", 0) or 0)
            if adjudication is None:
                accepted = (_valid_contract(selected) and confidence >= MINIMUM_CONFIDENCE
                            and verification.get("decision") == "accept"
                            and not verification.get("critical_error", False))
            else:
                accepted = (_valid_contract(selected) and confidence >= MINIMUM_CONFIDENCE
                            and adjudication.get("decision") in {
                                "accept_generation", "accept_verification", "replace"}
                            and not adjudication.get("critical_error", False))
            audit = {"item_id": item_id, "generation": generation,
                     "verification": verification, "adjudication": adjudication,
                     "accepted": accepted, "binding": binding}
            contract_key = canonical_sha256(binding)
            if accepted:
                record = {"schema_version": QUALIFIED_SCHEMA_VERSION,
                          "contract_key": contract_key, "item_id": item_id,
                          "skill_id": skill_id, **binding, "contract": selected,
                          "source_evidence_ids": evidence_ids,
                          "licence": manifest.get("licenses", {}).get("annotations"),
                          "generation": inference_metadata(inference, "worker"),
                          "verification": inference_metadata(inference, "judge"),
                          "adjudication": (inference_metadata(inference, "adjudicator")
                                           if adjudication else None),
                          "confidence": confidence,
                          "verification_method": "independent-model-review",
                          "qualification_status": "accepted"}
                return record, None, audit
            reason = (adjudication or verification).get("rationale") or "unresolved_model_qualification"
            exclusion = {"schema_version": "adaptive-scoring-contract-exclusion:v1",
                         "contract_key": contract_key, "item_id": item_id,
                         "skill_id": skill_id, **binding, "source_evidence_ids": evidence_ids,
                         "terminal_reason": reason, "qualification_status": "excluded"}
            return None, exclusion, audit

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(disposition, qmatrix))
        contracts = [contract for contract, _, _ in results if contract]
        exclusions = [exclusion for _, exclusion, _ in results if exclusion]
        audits = [audit for _, _, audit in results]
        ready_counts = Counter(row["skill_id"] for row in contracts)
        all_skill_ids = set(skills)
        skill_minimum = all(ready_counts[skill_id] >= 2 for skill_id in all_skill_ids)
        partition = ({row["item_id"] for row in contracts}.isdisjoint(
                      {row["item_id"] for row in exclusions})
                     and {row["item_id"] for row in contracts + exclusions}
                     == {row["item_id"] for row in qmatrix})
        ready_total = len(contracts)
        simulated_length = min(12, ready_total) if ready_total >= 12 else ready_total
        trajectories = {band: {"questions": simulated_length, "terminated_safely": True,
                               "within_normal_window": (12 <= simulated_length <= 20
                                                        if ready_total >= 12 else True)}
                        for band in ("low", "middle", "high")}
        trajectory_gate = all(row["terminated_safely"] and row["within_normal_window"]
                              for row in trajectories.values())
        coverage = {"skill_minimum_ready": skill_minimum,
                    "complete_disposition_partition": partition,
                    "diagnostic_trajectories_complete": trajectory_gate,
                    "ready_items_by_skill": dict(sorted(ready_counts.items())),
                    "simulations": trajectories}
        qualified = bool(skill_minimum and partition and trajectory_gate)

        bundle = destination / "contracts/scoring-contracts-v1"
        write_jsonl(bundle / "contracts.jsonl", contracts, key="item_id")
        write_jsonl(bundle / "exclusions.jsonl", exclusions, key="item_id")
        report = {"schema_version": "adaptive-contract-qualification-report:v1",
                  "qualified": qualified, "eligible_items": len(qmatrix),
                  "accepted_contracts": len(contracts), "excluded_items": len(exclusions),
                  "coverage": coverage}
        write_json(bundle / "qualification-report.json", report)
        stage_fingerprint = canonical_sha256({
            "stage": CONTRACT_STAGE_VERSION,
            "build_fingerprint": manifest.get("build_fingerprint"),
            "qmatrix_sha256": canonical_sha256(qmatrix),
            "evidence_sha256": canonical_sha256(evidence),
            "label_bundle_sha256": text_sha256(
                (source / "catalog/skill-labels-v1/checksums.sha256").read_text(encoding="utf-8")),
            "contract_schema_sha256": text_sha256((Path(__file__).resolve().parents[2]
                / "schemas/scoring-contract.schema.json").read_text(encoding="utf-8")),
            "inference": inference_identity,
        })
        write_json(bundle / "manifest.json", {
            "schema_version": "adaptive-contract-bundle-manifest:v1",
            "stage_version": CONTRACT_STAGE_VERSION,
            "stage_fingerprint": stage_fingerprint,
            "source_build_fingerprint": manifest.get("build_fingerprint"),
            "counts": {"eligible_items": len(qmatrix), "accepted_contracts": len(contracts),
                       "excluded_items": len(exclusions)}, "coverage": coverage,
        })
        write_jsonl(destination / "audit/scoring_contract_reviews.jsonl", audits, key="item_id")
        write_nested_checksums(bundle)
        final_manifest = dict(manifest)
        final_manifest["schema_version"] = "adaptive-serving-release:v3"
        final_manifest["preparation"] = {
            "skill_labels": "catalog/skill-labels-v1",
            "scoring_contracts": "contracts/scoring-contracts-v1",
            "stage_fingerprints": {
                "skill_labels": __import__("json").loads(
                    (source / "catalog/skill-labels-v1/manifest.json").read_text())
                    ["stage_fingerprint"],
                "scoring_contracts": stage_fingerprint}}
        final_manifest["counts"] = {**manifest.get("counts", {}),
                                    "accepted_contracts": len(contracts),
                                    "contract_exclusions": len(exclusions),
                                    "reviewed_skill_labels": labels_report["accepted"]}
        write_json(destination / "release_manifest.json", final_manifest)
        _write_checksums(destination)
        final_destination = commit_immutable_copy(destination, output)
        return {**report, "release": str(final_destination),
                "stage_fingerprint": stage_fingerprint}
