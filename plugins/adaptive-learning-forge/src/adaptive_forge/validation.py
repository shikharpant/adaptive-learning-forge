from __future__ import annotations

import json
import hashlib
import math
import re
from collections import Counter
from pathlib import Path

from .integrity import verify_checksum_ledger
from .prerequisites import RequirementGroup
from .preparation import canonical_sha256, text_sha256, serving_evidence_sha256


def _schema_errors(schema_name: str, rows: list[dict]) -> list[dict]:
    try:
        import jsonschema
        schema_path = Path(__file__).resolve().parents[2] / "schemas" / schema_name
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (ImportError, OSError, json.JSONDecodeError) as exc:
        return [{"code": "schema_validator_unavailable", "schema": schema_name, "message": str(exc)}]
    issues = []
    for index, row in enumerate(rows, 1):
        for error in jsonschema.Draft202012Validator(schema).iter_errors(row):
            issues.append({"code": "schema_validation_error", "schema": schema_name,
                           "record": index, "path": list(error.absolute_path), "message": error.message})
    return issues


def read_jsonl(path: Path, errors: list[dict]) -> list[dict]:
    rows = []
    if not path.is_file():
        errors.append({"code": "missing_artifact", "path": str(path)})
        return rows
    try:
        if path.stat().st_size > 512 * 1024 * 1024:
            errors.append({"code": "artifact_too_large", "path": str(path)})
            return rows
        with path.open("r", encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                if number > 1_000_000:
                    errors.append({"code": "artifact_record_limit_exceeded", "path": str(path)})
                    break
                if len(line.encode("utf-8")) > 2 * 1024 * 1024:
                    errors.append({"code": "jsonl_record_too_large", "path": str(path),
                                   "line": number})
                    continue
                if not line.strip(): continue
                try: row = json.loads(line)
                except json.JSONDecodeError as exc:
                    errors.append({"code": "invalid_jsonl", "path": str(path), "line": number,
                                   "message": str(exc)})
                    continue
                if not isinstance(row, dict):
                    errors.append({"code": "invalid_jsonl_record", "path": str(path), "line": number})
                    continue
                rows.append(row)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append({"code": "unreadable_artifact", "path": str(path), "message": str(exc)})
    return rows


def _accepted_judgment(value: dict) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        confidence = float(value.get("confidence", 0))
    except (TypeError, ValueError):
        return False
    return (value.get("decision") == "accept" and math.isfinite(confidence) and confidence >= .90
            and not value.get("critical_error", False))


class ReleaseValidator:
    def validate(self, root: str | Path) -> dict:
        """Validate a release and fail closed on malformed untrusted records."""
        try:
            return self._validate(root)
        except (OSError, UnicodeError, TypeError, ValueError, KeyError, AttributeError) as exc:
            return {"schema_version": "adaptive-release-validation:v1", "valid": False,
                    "errors": [{"code": "malformed_release_structure",
                                "message": f"{type(exc).__name__}: {exc}"}],
                    "warnings": [], "metrics": {}, "release_status": None}

    def _validate(self, root: str | Path) -> dict:
        root = Path(root); errors: list[dict] = []; warnings: list[dict] = []
        allowed_files = {
            "release_manifest.json", "checksums.sha256",
            "graph/nodes.jsonl", "graph/edges.jsonl", "graph/evidence.jsonl",
            "graph/skills.jsonl", "qmatrix/primary_q_matrix.jsonl",
            "psychometrics/scoring_specs.jsonl",
            "psychometrics/skill_mastery_priors.jsonl",
            "psychometrics/model_spec.json",
            "prerequisites/requirement_groups.jsonl",
            "audit/source_inventory.json", "audit/objectives.jsonl",
            "audit/model_reviews.jsonl", "audit/exclusions.jsonl",
            "audit/dedupe_decisions.jsonl",
            "audit/sol_high_qualification.jsonl",
            "audit/model_qualification_report.json",
            "catalog/skill-labels-v1/labels.jsonl",
            "catalog/skill-labels-v1/review-report.json",
            "catalog/skill-labels-v1/manifest.json",
            "catalog/skill-labels-v1/checksums.sha256",
            "contracts/scoring-contracts-v1/contracts.jsonl",
            "contracts/scoring-contracts-v1/exclusions.jsonl",
            "contracts/scoring-contracts-v1/qualification-report.json",
            "contracts/scoring-contracts-v1/manifest.json",
            "contracts/scoring-contracts-v1/checksums.sha256",
            "audit/skill_label_reviews.jsonl",
            "audit/scoring_contract_reviews.jsonl",
            "audit/preparation_feedback.jsonl",
        }
        for path in root.rglob("*") if root.exists() else ():
            if path.is_symlink():
                errors.append({"code": "release_symlink_forbidden",
                               "path": path.relative_to(root).as_posix()})
            if path.is_file():
                relative = path.relative_to(root).as_posix()
                if (relative not in allowed_files
                        and not re.fullmatch(r"audit/remediation_round_[1-9][0-9]*\.jsonl", relative)):
                    errors.append({"code": "unexpected_release_artifact", "path": relative})
        try: manifest = json.loads((root / "release_manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"schema_version": "adaptive-release-validation:v1", "valid": False,
                    "errors": [{"code": "invalid_manifest", "message": str(exc)}], "warnings": []}
        if not isinstance(manifest, dict):
            return {"schema_version": "adaptive-release-validation:v1", "valid": False,
                    "errors": [{"code": "invalid_manifest", "message": "manifest must be an object"}],
                    "warnings": []}
        integrity_errors, _ = verify_checksum_ledger(root)
        errors.extend(integrity_errors)
        nodes = read_jsonl(root / "graph/nodes.jsonl", errors)
        edges = read_jsonl(root / "graph/edges.jsonl", errors)
        evidence = read_jsonl(root / "graph/evidence.jsonl", errors)
        skills = read_jsonl(root / "graph/skills.jsonl", errors)
        qrows = read_jsonl(root / "qmatrix/primary_q_matrix.jsonl", errors)
        scoring = read_jsonl(root / "psychometrics/scoring_specs.jsonl", errors)
        priors = read_jsonl(root / "psychometrics/skill_mastery_priors.jsonl", errors)
        groups = read_jsonl(root / "prerequisites/requirement_groups.jsonl", errors)
        reviews = read_jsonl(root / "audit/model_reviews.jsonl", errors)
        objectives = read_jsonl(root / "audit/objectives.jsonl", errors)
        exclusions = read_jsonl(root / "audit/exclusions.jsonl", errors)
        dedupe_decisions = read_jsonl(root / "audit/dedupe_decisions.jsonl", errors)
        release_schema = manifest.get("schema_version")
        labels: list[dict] = []
        contracts: list[dict] = []
        contract_exclusions: list[dict] = []
        if release_schema == "adaptive-serving-release:v3":
            labels = read_jsonl(root / "catalog/skill-labels-v1/labels.jsonl", errors)
            contracts = read_jsonl(root / "contracts/scoring-contracts-v1/contracts.jsonl", errors)
            contract_exclusions = read_jsonl(
                root / "contracts/scoring-contracts-v1/exclusions.jsonl", errors)
            for relative in ("catalog/skill-labels-v1", "contracts/scoring-contracts-v1"):
                nested_errors, _ = verify_checksum_ledger(root / relative)
                errors.extend({**row, "bundle": relative} for row in nested_errors)
        try: inventory = json.loads((root / "audit/source_inventory.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            inventory = {}
            errors.append({"code": "invalid_source_inventory", "message": str(exc)})
        if not isinstance(inventory, dict):
            errors.append({"code": "invalid_source_inventory", "message": "inventory must be an object"})
            inventory = {}
        inventory_records = inventory.get("records", [])
        if not isinstance(inventory_records, list):
            inventory_records = []
        errors.extend(_schema_errors("serving-release.schema.json", [manifest]))
        errors.extend(_schema_errors("node.schema.json", nodes))
        errors.extend(_schema_errors("edge.schema.json", edges))
        errors.extend(_schema_errors("evidence-block.schema.json", evidence))
        errors.extend(_schema_errors("qmatrix-entry.schema.json", qrows))
        errors.extend(_schema_errors("scoring-spec.schema.json", scoring))
        errors.extend(_schema_errors("mastery-prior.schema.json", priors))
        errors.extend(_schema_errors("requirement-group.schema.json", groups))
        errors.extend(_schema_errors("audit-assertion.schema.json", reviews))
        errors.extend(_schema_errors("objective.schema.json", objectives))
        errors.extend(_schema_errors("exclusion.schema.json", exclusions))
        errors.extend(_schema_errors("dedupe-decision.schema.json", dedupe_decisions))
        errors.extend(_schema_errors("source-inventory.schema.json", [inventory]))
        if release_schema == "adaptive-serving-release:v3":
            errors.extend(_schema_errors("reviewed-skill-label.schema.json", labels))
            errors.extend(_schema_errors("qualified-scoring-contract.schema.json", contracts))
            errors.extend(_schema_errors("scoring-contract-exclusion.schema.json",
                                         contract_exclusions))
            errors.extend(_schema_errors("scoring-contract.schema.json",
                                         [row.get("contract", {}) for row in contracts]))
        qualification_path = root / "audit/model_qualification_report.json"
        audit_path = root / "audit/sol_high_qualification.jsonl"
        qualification = None
        audit_rows: list[dict] = []
        if qualification_path.exists() or audit_path.exists() or manifest.get("model_qualification") is not None:
            try:
                qualification = json.loads(qualification_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append({"code": "invalid_qualification_report", "message": str(exc)})
            audit_rows = read_jsonl(audit_path, errors)
            if qualification is not None:
                errors.extend(_schema_errors("model-qualification.schema.json", [qualification]))
                if (manifest.get("model_qualification") is not None
                        and qualification != manifest.get("model_qualification")):
                    errors.append({"code": "qualification_manifest_mismatch"})
            errors.extend(_schema_errors("qualification-audit.schema.json", audit_rows))
        active_reviews = [row for row in reviews if isinstance(row.get("proposal"), dict)
                          and row.get("active", True)
                          and _accepted_judgment(row.get("judgment", {}))]
        node_ids = {row.get("id") for row in nodes}; evidence_ids = {row.get("id") for row in evidence}
        nodes_by_id = {row.get("id"): row for row in nodes}
        course_ids = {row.get("id") for row in nodes if row.get("type") == "course"}
        if len(course_ids) != 1:
            errors.append({"code": "invalid_course_root_count", "actual": len(course_ids)})
        if len(node_ids) != len(nodes): errors.append({"code": "duplicate_node_id"})
        if len({row.get("id") for row in edges}) != len(edges): errors.append({"code": "duplicate_edge_id"})
        if len(evidence_ids) != len(evidence): errors.append({"code": "duplicate_evidence_id"})
        for node in nodes:
            if set(node.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_node_evidence", "node_id": node.get("id")})
        for objective in objectives:
            if objective.get("origin") not in {"source-stated", "luna-medium-inferred"}:
                errors.append({"code": "invalid_objective_origin", "objective_id": objective.get("id")})
            if set(objective.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_objective_evidence", "objective_id": objective.get("id")})
            if nodes_by_id.get(objective.get("resource_id"), {}).get("type") != "resource":
                errors.append({"code": "dangling_objective_resource", "objective_id": objective.get("id")})
            authorizations = [row for row in reviews
                              if row.get("assertion_type") == "skill"
                              and _accepted_judgment(row.get("judgment", {}))
                              and (row.get("objective_id") == objective.get("id")
                                   or (not row.get("objective_id")
                                       and row.get("objective") == objective.get("statement")))]
            if not authorizations:
                errors.append({"code": "objective_without_accepted_skill",
                               "objective_id": objective.get("id")})
        if len({row.get("id") for row in skills}) != len(skills): errors.append({"code": "duplicate_skill_id"})
        if {row.get("id") for row in skills} != {row.get("id") for row in nodes if row.get("type") == "skill"}:
            errors.append({"code": "skill_node_ledger_mismatch"})
        for record in evidence:
            if not record.get("locator") or not record.get("excerpt") or not record.get("license"):
                errors.append({"code": "incomplete_evidence", "evidence_id": record.get("id")})
            excerpt_hash = record.get("excerpt_sha256")
            excerpt = record.get("excerpt")
            if (excerpt_hash and isinstance(excerpt, str)
                    and hashlib.sha256(excerpt.encode()).hexdigest() != excerpt_hash):
                errors.append({"code": "evidence_excerpt_checksum_mismatch", "evidence_id": record.get("id")})
            matching_sources = [row for row in inventory_records if isinstance(row, dict)
                                and row.get("sha256") == record.get("source_sha256")]
            if not matching_sources:
                errors.append({"code": "evidence_source_not_in_inventory",
                               "evidence_id": record.get("id")})
            elif record.get("license") not in {row.get("license") for row in matching_sources}:
                errors.append({"code": "evidence_license_mismatch",
                               "evidence_id": record.get("id")})
        for model_review in reviews:
            missing = set(model_review.get("evidence_ids", ())) - evidence_ids
            if missing:
                errors.append({"code": "dangling_review_evidence",
                               "assertion_type": model_review.get("assertion_type")})
            if model_review.get("active", True) and not _accepted_judgment(model_review.get("judgment", {})):
                errors.append({"code": "active_review_not_accepted",
                               "assertion_type": model_review.get("assertion_type")})
        for audit_row in audit_rows:
            if set(audit_row.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_qualification_evidence",
                               "family": audit_row.get("family")})
        referenced_evidence = set()
        for collection in (nodes, edges, objectives, reviews, groups, audit_rows, exclusions,
                           dedupe_decisions):
            for row in collection:
                referenced_evidence.update(row.get("evidence_ids", ()))
                referenced_evidence.update(row.get("evidence", ()))
        if evidence_ids - referenced_evidence:
            errors.append({"code": "unreferenced_evidence",
                           "evidence_ids": sorted(evidence_ids - referenced_evidence)})
        for exclusion in exclusions:
            if set(exclusion.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_exclusion_evidence",
                               "exclusion_id": exclusion.get("id")})
        for decision in dedupe_decisions:
            if set(decision.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_dedupe_evidence"})
            if decision.get("decision") == "merge" and decision.get("canonical_skill_id") not in node_ids:
                errors.append({"code": "dangling_dedupe_canonical_skill"})
            if decision.get("decision") == "unresolved":
                errors.append({"code": "unresolved_skill_deduplication"})
            if decision.get("method") == "luna-sol-reviewed":
                worker = decision.get("worker_proposal", {})
                judge = decision.get("judge", {})
                adjudicator = decision.get("adjudicator")
                if not _accepted_judgment(judge):
                    if not _accepted_judgment(adjudicator or {}):
                        errors.append({"code": "dedupe_decision_not_authorized"})
                if decision.get("decision") == "merge":
                    if (worker.get("decision") != "merge"
                            or worker.get("canonical_skill_id") != decision.get("canonical_skill_id")
                            or not _accepted_judgment(adjudicator or {})):
                        errors.append({"code": "dedupe_merge_without_sol_high_authority"})
                elif decision.get("decision") == "distinct" and worker.get("decision") != "distinct":
                    errors.append({"code": "dedupe_distinct_worker_mismatch"})
        logical_edges = [(row.get("relation"), row.get("source"), row.get("target"),
                          row.get("mapping_role")) for row in edges]
        if len(logical_edges) != len(set(logical_edges)):
            errors.append({"code": "duplicate_logical_edge"})
        for edge in edges:
            if edge.get("source") not in node_ids or edge.get("target") not in node_ids:
                errors.append({"code": "dangling_endpoint", "edge_id": edge.get("id")})
            if edge.get("review_status") != "accepted":
                errors.append({"code": "nonaccepted_serving_edge", "edge_id": edge.get("id")})
            missing = set(edge.get("evidence", ())) - evidence_ids
            if missing: errors.append({"code": "dangling_evidence", "edge_id": edge.get("id")})
            if edge.get("relation") in {"teaches", "assesses"} and edge.get("mapping_role") not in {"primary", "supporting"}:
                errors.append({"code": "mapping_role_missing", "edge_id": edge.get("id")})
            if edge.get("relation") == "contains" and edge.get("mapping_role") is not None:
                errors.append({"code": "mapping_role_forbidden", "edge_id": edge.get("id")})
            relation = edge.get("relation")
            source_type = nodes_by_id.get(edge.get("source"), {}).get("type")
            target_type = nodes_by_id.get(edge.get("target"), {}).get("type")
            allowed = ((relation == "contains" and source_type in {"course", "resource"}
                        and target_type in {"resource", "item"})
                       or (relation == "teaches" and source_type == "resource" and target_type == "skill")
                       or (relation == "assesses" and source_type == "item" and target_type == "skill"))
            if not allowed:
                errors.append({"code": "invalid_edge_endpoint_types", "edge_id": edge.get("id")})
            if relation in {"teaches", "assesses"} and not edge.get("evidence"):
                errors.append({"code": "mapping_evidence_missing", "edge_id": edge.get("id")})
        assesses = {(row.get("source"), row.get("target")): row for row in edges if row.get("relation") == "assesses"}
        teaches = Counter(row.get("target") for row in edges if row.get("relation") == "teaches")
        assessed = Counter(row.get("target") for row in edges if row.get("relation") == "assesses" and row.get("mapping_role") == "primary")
        scoring_ids = {row.get("item_id") for row in scoring if row.get("review_status") == "accepted"}
        if len(scoring_ids) != len(scoring): errors.append({"code": "duplicate_or_nonaccepted_scoring_spec"})
        for spec in scoring:
            if spec.get("schema_version") != "adaptive-scoring-spec:v1" or spec.get("parameter_status") != "provisional":
                errors.append({"code": "invalid_scoring_spec", "item_id": spec.get("item_id")})
            if not spec.get("acceptable_answers") or not spec.get("worked_solution") or not spec.get("rubric"):
                errors.append({"code": "incomplete_scoring_contract", "item_id": spec.get("item_id")})
            for criterion in spec.get("rubric", []):
                if set(criterion) != {"criterion", "points"} or not criterion.get("criterion") or criterion.get("points", 0) <= 0:
                    errors.append({"code": "invalid_scoring_criterion", "item_id": spec.get("item_id")})
        qkeys = [(row.get("item_id"), row.get("skill_id")) for row in qrows]
        if len(qkeys) != len(set(qkeys)): errors.append({"code": "duplicate_qmatrix_entry"})
        for row in qrows:
            if row.get("mapping_role") != "primary" or row.get("q") != 1:
                errors.append({"code": "invalid_qmatrix_role", "item_id": row.get("item_id")})
            if (row.get("item_id"), row.get("skill_id")) not in assesses:
                errors.append({"code": "qmatrix_edge_missing", "item_id": row.get("item_id")})
            elif assesses[(row.get("item_id"), row.get("skill_id"))].get("mapping_role") != "primary":
                errors.append({"code": "qmatrix_edge_not_primary", "item_id": row.get("item_id")})
            if row.get("item_id") not in scoring_ids:
                errors.append({"code": "scoring_spec_missing", "item_id": row.get("item_id")})
            mapping_reviews = [review for review in active_reviews
                               if review.get("assertion_type") == "mapping"
                               and review.get("proposal", {}).get("item_id") == row.get("item_id")
                               and review.get("proposal", {}).get("skill_id") == row.get("skill_id")]
            if len(mapping_reviews) != 1:
                errors.append({"code": "active_mapping_review_count", "item_id": row.get("item_id"),
                               "actual": len(mapping_reviews), "expected": 1})
            item_prompt = next((node.get("prompt") for node in nodes if node.get("id") == row.get("item_id")), None)
            scoring_reviews = [review for review in active_reviews
                               if review.get("assertion_type") == "scoring_item" and
                               (review.get("proposal", {}).get("item_id") == row.get("item_id")
                                or review.get("proposal", {}).get("prompt") == item_prompt)]
            if len(scoring_reviews) != 1:
                errors.append({"code": "active_scoring_review_count", "item_id": row.get("item_id"),
                               "actual": len(scoring_reviews), "expected": 1})
        item_ids = {row.get("id") for row in nodes if row.get("type") == "item"}
        normalized_prompts = [" ".join(str(row.get("prompt", "")).casefold().split())
                              for row in nodes if row.get("type") == "item"]
        if len(normalized_prompts) != len(set(normalized_prompts)):
            errors.append({"code": "duplicate_item_prompt"})
        q_item_ids = {row.get("item_id") for row in qrows}
        if item_ids != q_item_ids:
            errors.append({"code": "item_qmatrix_coverage_mismatch",
                           "items_without_q": sorted(item_ids - q_item_ids),
                           "q_without_items": sorted(q_item_ids - item_ids)})
        if scoring_ids != q_item_ids:
            errors.append({"code": "scoring_qmatrix_coverage_mismatch"})
        primary_per_item = Counter(row.get("item_id") for row in qrows)
        for item_id in item_ids:
            if primary_per_item[item_id] != 1:
                errors.append({"code": "item_primary_mapping_count", "item_id": item_id,
                               "actual": primary_per_item[item_id], "expected": 1})
        primary_assesses = {(row.get("source"), row.get("target")) for row in edges
                            if row.get("relation") == "assesses"
                            and row.get("mapping_role") == "primary"}
        if primary_assesses != set(qkeys):
            errors.append({"code": "primary_assesses_qmatrix_mismatch"})
        for skill in skills:
            if skill.get("status") != "accepted" or not skill.get("statement") or not skill.get("action") or not skill.get("object"):
                errors.append({"code": "invalid_serving_skill", "skill_id": skill.get("id")})
            if set(skill.get("evidence_ids", ())) - evidence_ids:
                errors.append({"code": "dangling_skill_evidence", "skill_id": skill.get("id")})
            skill_reviews = [review for review in active_reviews
                             if review.get("assertion_type") == "skill"
                             and review.get("proposal", {}).get("statement") == skill.get("statement")]
            if len(skill_reviews) != 1:
                errors.append({"code": "active_skill_review_count", "skill_id": skill.get("id"),
                               "actual": len(skill_reviews), "expected": 1})
            if not teaches[skill.get("id")]: errors.append({"code": "untaught_serving_skill", "skill_id": skill.get("id")})
            if assessed[skill.get("id")] < 2: errors.append({"code": "insufficient_practice_items", "skill_id": skill.get("id")})
        if not skills:
            errors.append({"code": "empty_skill_catalog"})
        if not qrows:
            errors.append({"code": "empty_qmatrix"})
        resources = {row.get("id") for row in nodes if row.get("type") == "resource"}
        taught_resources = {row.get("source") for row in edges if row.get("relation") == "teaches"}
        for resource_id in sorted(resources - taught_resources):
            errors.append({"code": "resource_without_skill", "resource_id": resource_id})

        active_mapping_keys = {(row.get("proposal", {}).get("item_id"),
                                row.get("proposal", {}).get("skill_id"))
                               for row in active_reviews if row.get("assertion_type") == "mapping"}
        if active_mapping_keys != set(qkeys):
            errors.append({"code": "active_mapping_serving_mismatch"})
        active_skill_statements = [row.get("proposal", {}).get("statement") for row in active_reviews
                                   if row.get("assertion_type") == "skill"]
        if (set(active_skill_statements) != {row.get("statement") for row in skills}
                or len(active_skill_statements) != len(set(active_skill_statements))):
            errors.append({"code": "active_skill_serving_mismatch"})
        active_scoring_ids = []
        for review in active_reviews:
            if review.get("assertion_type") != "scoring_item":
                continue
            proposal = review.get("proposal", {})
            item_id = proposal.get("item_id")
            if not item_id:
                matches = [row.get("id") for row in nodes if row.get("type") == "item"
                           and row.get("prompt") == proposal.get("prompt")]
                item_id = matches[0] if len(matches) == 1 else None
            active_scoring_ids.append(item_id)
        if (set(active_scoring_ids) != scoring_ids
                or len(active_scoring_ids) != len(set(active_scoring_ids))):
            errors.append({"code": "active_scoring_serving_mismatch"})

        contains_graph: dict[str, set[str]] = {}
        parents = Counter()
        for edge in edges:
            if edge.get("relation") == "contains":
                source, target = edge.get("source"), edge.get("target")
                if source is not None and target is not None:
                    contains_graph.setdefault(source, set()).add(target)
                    parents[target] += 1
        for node in nodes:
            if node.get("type") in {"resource", "item"} and parents[node["id"]] != 1:
                errors.append({"code": "invalid_structural_parent_count", "node_id": node["id"],
                               "actual": parents[node["id"]]})
        structural_visiting, structural_visited = set(), set()
        def structural_cycle(node):
            if node in structural_visiting: return True
            if node in structural_visited: return False
            structural_visiting.add(node)
            if any(structural_cycle(child) for child in contains_graph.get(node, ())): return True
            structural_visiting.remove(node); structural_visited.add(node); return False
        if any(structural_cycle(node) for node in list(contains_graph)):
            errors.append({"code": "contains_cycle"})
        hard_graph: dict[str, set[str]] = {}
        skill_ids = {row.get("id") for row in skills}
        if len({row.get("id") for row in groups}) != len(groups):
            errors.append({"code": "duplicate_requirement_group_id"})
        group_shapes = [(row.get("dependent_skill_id"), row.get("mode"), row.get("strength"))
                        for row in groups]
        if len(group_shapes) != len(set(group_shapes)):
            errors.append({"code": "duplicate_requirement_group_shape"})
        for raw in groups:
            try: group = RequirementGroup.from_dict(raw)
            except (KeyError, ValueError) as exc:
                errors.append({"code": "invalid_requirement_group", "message": str(exc)}); continue
            if group.review_status != "accepted": errors.append({"code": "nonaccepted_requirement_group", "group_id": group.id})
            if group.dependent_skill_id not in skill_ids or not set(group.member_skill_ids) <= skill_ids:
                errors.append({"code": "dangling_requirement_member", "group_id": group.id})
            if (group.dependent_skill_id in group.member_skill_ids
                    or len(group.member_skill_ids) != len(set(group.member_skill_ids))):
                errors.append({"code": "invalid_requirement_members", "group_id": group.id})
            if set(group.evidence_ids) - evidence_ids:
                errors.append({"code": "dangling_requirement_evidence", "group_id": group.id})
            if not group.evidence_ids:
                errors.append({"code": "requirement_evidence_missing", "group_id": group.id})
            expected_classification = ("alternative" if group.mode == "any_of" else
                                       "soft" if group.strength == "soft" else "hard")
            for member in group.member_skill_ids:
                authorizations = [review for review in active_reviews
                                  if review.get("assertion_type") == "prerequisite"
                                  and review.get("proposal", {}).get("dependent_skill_id") == group.dependent_skill_id
                                  and review.get("proposal", {}).get("prerequisite_skill_id") == member
                                  and review.get("proposal", {}).get("classification") == expected_classification]
                if len(authorizations) != 1:
                    errors.append({"code": "active_prerequisite_review_count", "group_id": group.id,
                                   "member_skill_id": member, "actual": len(authorizations), "expected": 1})
                elif (not set(authorizations[0].get("proposal", {}).get("evidence_ids", ()))
                      or not set(authorizations[0].get("proposal", {}).get("evidence_ids", ()))
                      <= set(group.evidence_ids)
                      or not set(authorizations[0].get("proposal", {}).get("evidence_ids", ()))
                      <= set(authorizations[0].get("evidence_ids", ()))):
                    errors.append({"code": "prerequisite_authorization_evidence_mismatch",
                                   "group_id": group.id, "member_skill_id": member})
            if group.strength == "hard": hard_graph.setdefault(group.dependent_skill_id, set()).update(group.member_skill_ids)
        visiting, visited = set(), set()
        def cycle(node):
            if node in visiting: return True
            if node in visited: return False
            visiting.add(node)
            if any(cycle(child) for child in hard_graph.get(node, ())): return True
            visiting.remove(node); visited.add(node); return False
        if any(cycle(node) for node in list(hard_graph)): errors.append({"code": "hard_prerequisite_cycle"})
        serving_requirements = set()
        for group in groups:
            classification = ("alternative" if group.get("mode") == "any_of" else
                              "soft" if group.get("strength") == "soft" else "hard")
            for member in group.get("member_skill_ids", []):
                serving_requirements.add((classification, group.get("dependent_skill_id"), member))
        authorized_requirements = set()
        for review in active_reviews:
            if review.get("assertion_type") != "prerequisite":
                continue
            proposal = review.get("proposal", {})
            classification = proposal.get("classification")
            dependent = proposal.get("dependent_skill_id")
            prerequisite = proposal.get("prerequisite_skill_id")
            if (dependent not in skill_ids or prerequisite not in skill_ids
                    or dependent == prerequisite):
                errors.append({"code": "invalid_active_prerequisite_endpoint"})
                continue
            if classification != "reject":
                key = (classification, dependent, prerequisite)
                authorized_requirements.add(key)
                if (not proposal.get("evidence_ids")
                        or not set(proposal.get("evidence_ids", ())) <= set(review.get("evidence_ids", ()))):
                    errors.append({"code": "invalid_active_prerequisite_evidence"})
        if authorized_requirements != serving_requirements:
            errors.append({"code": "active_prerequisite_serving_mismatch"})
        if not inventory.get("release_allowed"): errors.append({"code": "license_gate_not_passed"})
        statuses_ready = (bool(inventory_records) and all(isinstance(row, dict)
                          and row.get("status") == "ready" for row in inventory_records))
        production_ready = statuses_ready and all(row.get("license_evidence_sha256")
                                                  and row.get("license_evidence_verified") is True
                                                  for row in inventory_records if isinstance(row, dict))
        if inventory.get("release_allowed") is not statuses_ready:
            errors.append({"code": "source_inventory_release_flag_mismatch"})
        if inventory.get("production_release_allowed") is not production_ready:
            errors.append({"code": "source_inventory_production_flag_mismatch"})
        inventory_fingerprints = [row.get("sha256") for row in inventory_records
                                  if isinstance(row, dict) and isinstance(row.get("sha256"), str)]
        manifest_fingerprints = (manifest.get("source_fingerprints")
                                 if isinstance(manifest.get("source_fingerprints"), list) else [])
        if (len(inventory_fingerprints) != len(inventory_records)
                or any(not isinstance(value, str) for value in manifest_fingerprints)
                or sorted(inventory_fingerprints) != sorted(manifest_fingerprints)):
            errors.append({"code": "source_fingerprint_inventory_mismatch"})
        try:
            model_spec = json.loads((root / "psychometrics/model_spec.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            model_spec = {}
            errors.append({"code": "invalid_model_spec", "message": str(exc)})
        errors.extend(_schema_errors("model-spec.schema.json", [model_spec]))
        if {row.get("skill_id") for row in priors} != {row.get("id") for row in skills}:
            errors.append({"code": "mastery_prior_skill_mismatch"})
        if release_schema not in {"adaptive-serving-release:v2", "adaptive-serving-release:v3"}:
            errors.append({"code": "unsupported_release_schema"})
        if release_schema == "adaptive-serving-release:v3":
            if manifest.get("compiler_schema") != "adaptive-compiler:v10":
                errors.append({"code": "invalid_v3_compiler_schema"})
            skill_by_id = {row.get("id"): row for row in skills}
            label_ids = [row.get("skill_id") for row in labels]
            if label_ids != sorted(label_ids):
                errors.append({"code": "skill_labels_not_deterministically_sorted"})
            if len(label_ids) != len(set(label_ids)):
                errors.append({"code": "duplicate_reviewed_skill_label"})
            if set(label_ids) != set(skill_by_id):
                errors.append({"code": "reviewed_skill_label_coverage_mismatch"})
            normalized_labels = [" ".join(re.findall(r"[a-z0-9]+",
                                                      str(row.get("display_label", "")).casefold()))
                                 for row in labels]
            if len(normalized_labels) != len(set(normalized_labels)):
                errors.append({"code": "duplicate_normalized_skill_label"})
            for label in labels:
                skill = skill_by_id.get(label.get("skill_id"), {})
                if (label.get("source_statement") != skill.get("statement")
                        or label.get("source_statement_sha256")
                        != text_sha256(str(skill.get("statement", "")))):
                    errors.append({"code": "skill_label_source_statement_mismatch",
                                   "skill_id": label.get("skill_id")})
                if set(label.get("evidence_ids", ())) - evidence_ids:
                    errors.append({"code": "dangling_skill_label_evidence",
                                   "skill_id": label.get("skill_id")})
            q_by_item = {row.get("item_id"): row for row in qrows}
            node_by_id = {row.get("id"): row for row in nodes}
            evidence_by_id = {row.get("id"): row for row in evidence}
            dispositions = contracts + contract_exclusions
            disposition_ids = [row.get("item_id") for row in dispositions]
            if [row.get("item_id") for row in contracts] != sorted(
                    row.get("item_id") for row in contracts):
                errors.append({"code": "contracts_not_deterministically_sorted"})
            if [row.get("item_id") for row in contract_exclusions] != sorted(
                    row.get("item_id") for row in contract_exclusions):
                errors.append({"code": "contract_exclusions_not_deterministically_sorted"})
            if len(disposition_ids) != len(set(disposition_ids)):
                errors.append({"code": "duplicate_contract_disposition"})
            contract_keys = [row.get("contract_key") for row in dispositions]
            if len(contract_keys) != len(set(contract_keys)):
                errors.append({"code": "duplicate_contract_key"})
            if set(disposition_ids) != set(q_by_item):
                errors.append({"code": "contract_disposition_coverage_mismatch"})
            ready = Counter(row.get("skill_id") for row in contracts)
            for skill_id in skill_by_id:
                if ready[skill_id] < 2:
                    errors.append({"code": "insufficient_contract_ready_items",
                                   "skill_id": skill_id, "actual": ready[skill_id]})
            for disposition in dispositions:
                item_id = disposition.get("item_id")
                qrow = q_by_item.get(item_id, {})
                item = node_by_id.get(item_id, {})
                if disposition.get("skill_id") != qrow.get("skill_id"):
                    errors.append({"code": "contract_primary_mapping_endpoint_mismatch",
                                   "item_id": item_id})
                if disposition.get("release_build_fingerprint") != manifest.get("build_fingerprint"):
                    errors.append({"code": "contract_release_fingerprint_mismatch",
                                   "item_id": item_id})
                if disposition.get("item_content_sha256") != canonical_sha256(
                        {"prompt": item.get("prompt"), "title": item.get("title")}):
                    errors.append({"code": "contract_item_hash_mismatch", "item_id": item_id})
                if disposition.get("primary_mapping_sha256") != canonical_sha256(qrow):
                    errors.append({"code": "contract_mapping_hash_mismatch", "item_id": item_id})
                evidence_hashes = disposition.get("evidence_sha256", {})
                if (set(evidence_hashes) != set(disposition.get("evidence_ids", ()))
                        or any(evidence_id not in evidence_by_id
                               or evidence_hashes[evidence_id] != serving_evidence_sha256(
                                   evidence_by_id[evidence_id]) for evidence_id in evidence_hashes)):
                    errors.append({"code": "contract_evidence_hash_mismatch", "item_id": item_id})
                binding = {key: disposition.get(key) for key in (
                    "release_build_fingerprint", "item_id", "item_content_sha256",
                    "primary_mapping_sha256", "evidence_ids", "evidence_sha256",
                    "contract_prompt_version", "contract_schema_version",
                    "inference_policy_sha256")}
                if disposition.get("contract_key") != canonical_sha256(binding):
                    errors.append({"code": "contract_key_mismatch", "item_id": item_id})
                contract_payload = disposition.get("contract", {})
                if (contract_payload.get("evidence_ids") != disposition.get("evidence_ids")
                        or contract_payload.get("licence") != disposition.get("licence")):
                    errors.append({"code": "contract_payload_provenance_mismatch",
                                   "item_id": item_id})
            try:
                contract_report = json.loads((root / "contracts/scoring-contracts-v1/qualification-report.json").read_text())
                label_report = json.loads((root / "catalog/skill-labels-v1/review-report.json").read_text())
                contract_manifest = json.loads((root / "contracts/scoring-contracts-v1/manifest.json").read_text())
                label_manifest = json.loads((root / "catalog/skill-labels-v1/manifest.json").read_text())
            except (OSError, json.JSONDecodeError) as exc:
                errors.append({"code": "invalid_preparation_report", "message": str(exc)})
                contract_report, label_report, contract_manifest, label_manifest = {}, {}, {}, {}
            if not contract_report.get("qualified"):
                errors.append({"code": "contract_coverage_gate_not_passed"})
            simulations = contract_report.get("coverage", {}).get("simulations", {})
            if (set(simulations) != {"low", "middle", "high"}
                    or any(not row.get("terminated_safely")
                           or not row.get("within_normal_window")
                           or (len(contracts) >= 12 and not 12 <= row.get("questions", 0) <= 20)
                           or (len(contracts) < 12 and row.get("questions") != len(contracts))
                           for row in simulations.values())):
                errors.append({"code": "diagnostic_trajectory_gate_mismatch"})
            if not label_report.get("complete"):
                errors.append({"code": "skill_label_gate_not_passed"})
            if (label_report.get("population_size") != len(skills)
                    or label_report.get("accepted") != len(labels)
                    or label_manifest.get("counts", {}).get("serving_skills") != len(skills)
                    or label_manifest.get("counts", {}).get("accepted_labels") != len(labels)):
                errors.append({"code": "skill_label_bundle_count_mismatch"})
            if (contract_report.get("eligible_items") != len(qrows)
                    or contract_report.get("accepted_contracts") != len(contracts)
                    or contract_report.get("excluded_items") != len(contract_exclusions)
                    or contract_manifest.get("counts", {}).get("eligible_items") != len(qrows)
                    or contract_manifest.get("counts", {}).get("accepted_contracts") != len(contracts)
                    or contract_manifest.get("counts", {}).get("excluded_items")
                    != len(contract_exclusions)):
                errors.append({"code": "scoring_contract_bundle_count_mismatch"})
            preparation = manifest.get("preparation", {})
            stage_fingerprints = preparation.get("stage_fingerprints", {})
            if (stage_fingerprints.get("skill_labels")
                    != label_manifest.get("stage_fingerprint")
                    or stage_fingerprints.get("scoring_contracts")
                    != contract_manifest.get("stage_fingerprint")
                    or label_manifest.get("source_build_fingerprint")
                    != manifest.get("build_fingerprint")
                    or contract_manifest.get("source_build_fingerprint")
                    != manifest.get("build_fingerprint")):
                errors.append({"code": "preparation_stage_manifest_mismatch"})
        expected_model_roles = {
            "worker": {"model": "luna", "effort": "medium"},
            "judge": {"model": "sol", "effort": "low"},
            "adjudicator": {"model": "sol", "effort": "high"},
        }
        if manifest.get("model_roles") != expected_model_roles:
            errors.append({"code": "invalid_model_authorities"})
        if manifest.get("release_status") not in {"draft", "remediating", "model-qualified"}:
            errors.append({"code": "invalid_release_status"})
        model_qualification = (manifest.get("model_qualification")
                               if isinstance(manifest.get("model_qualification"), dict) else {})
        if manifest.get("release_status") == "model-qualified" and not model_qualification.get("qualified"):
            errors.append({"code": "qualification_claim_unsubstantiated"})
        if manifest.get("release_status") == "model-qualified":
            if not inventory.get("production_release_allowed"):
                errors.append({"code": "production_license_gate_not_passed"})
            inference_record = manifest.get("inference") if isinstance(manifest.get("inference"), dict) else {}
            if (inference_record.get("provider") != "codex"
                    or inference_record.get("production_capable") is not True):
                errors.append({"code": "nonproduction_inference_claim"})
            if (release_schema == "adaptive-serving-release:v3"
                    and inference_record.get("policy_version") != "adaptive-codex-inference:v6"):
                errors.append({"code": "stale_v3_inference_policy"})
            family_rows = model_qualification.get("families", [])
            families = {row.get("family"): row for row in family_rows if isinstance(row, dict)}
            required_families = ({"skills", "skill_labels", "mappings", "assessment_items",
                                  "scoring_contracts", "prerequisites"}
                                 if release_schema == "adaptive-serving-release:v3" else
                                 {"skills", "mappings", "scoring_items", "prerequisites"})
            for family in required_families:
                if not families.get(family, {}).get("qualified"):
                    errors.append({"code": "qualification_family_missing", "family": family})
            if any(not _accepted_judgment(row.get("decision", {})) for row in audit_rows):
                errors.append({"code": "unresolved_sol_high_audit_rejection"})
            active_population = Counter({
                "skills": sum(row.get("assertion_type") == "skill" for row in active_reviews),
                "mappings": sum(row.get("assertion_type") == "mapping" for row in active_reviews),
                ("assessment_items" if release_schema == "adaptive-serving-release:v3" else
                 "scoring_items"): sum(row.get("assertion_type") == "scoring_item"
                                       for row in active_reviews),
                "prerequisites": sum(row.get("assertion_type") == "prerequisite" for row in active_reviews),
            })
            if release_schema == "adaptive-serving-release:v3":
                active_population["skill_labels"] = len(labels)
                active_population["scoring_contracts"] = len(contracts)
            for family, population in active_population.items():
                if families.get(family, {}).get("population_size") != population:
                    errors.append({"code": "qualification_population_mismatch", "family": family,
                                   "expected": population,
                                   "actual": families.get(family, {}).get("population_size")})
                family_audits = [row for row in audit_rows if row.get("family") == family]
                if families.get(family, {}).get("sample_size") != len(family_audits):
                    errors.append({"code": "qualification_sample_count_mismatch", "family": family})
        expected_counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}
        actual_counts = {"nodes": len(nodes), "edges": len(edges), "evidence": len(evidence),
                         "skills": len(skills), "qmatrix_entries": len(qrows),
                         "items": sum(row.get("type") == "item" for row in nodes)}
        if release_schema == "adaptive-serving-release:v3":
            actual_counts.update({"accepted_contracts": len(contracts),
                                  "contract_exclusions": len(contract_exclusions),
                                  "reviewed_skill_labels": len(labels)})
        if any(expected_counts.get(key) != value for key, value in actual_counts.items()):
            errors.append({"code": "manifest_count_mismatch", "expected": expected_counts, "actual": actual_counts})
        return {"schema_version": "adaptive-release-validation:v1", "valid": not errors and not warnings,
                "errors": errors, "warnings": warnings, "metrics": {"nodes": len(nodes), "edges": len(edges),
                "evidence": len(evidence), "skills": len(skills), "qmatrix_entries": len(qrows)},
                "release_status": manifest.get("release_status")}
