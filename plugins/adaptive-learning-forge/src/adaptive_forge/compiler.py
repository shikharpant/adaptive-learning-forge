from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .evidence import build_evidence_records, retrieve_evidence
from .licensing import SourceInventory
from .project import ProjectSpec
from .sources import SourceParser


def _id(kind: str, value: str) -> str:
    slug = "-".join(part for part in "".join(c.lower() if c.isalnum() else " " for c in value).split())[:70]
    return f"{kind}:{slug}:{hashlib.sha256(value.encode()).hexdigest()[:8]}"


def _accepted(judgment: dict, *, minimum_confidence: float = .90) -> bool:
    if not isinstance(judgment, dict): return False
    try: confidence = float(judgment.get("confidence", 0))
    except (TypeError, ValueError): return False
    return (judgment.get("decision") == "accept" and math.isfinite(confidence)
            and confidence >= minimum_confidence and not judgment.get("critical_error", False))


_PREREQUISITE_STOPWORDS = {
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of",
    "on", "or", "the", "to", "using", "with", "accurately", "correctly",
}
MAX_EVIDENCE_BLOCKS_PER_SOURCE = 512
OBJECTIVE_EVIDENCE_BATCH_SIZE = 8
MAX_OBJECTIVES_PER_SOURCE = 1000


def _skill_terms(statement: str) -> set[str]:
    return {term for term in re.findall(r"[a-z0-9]+", statement.lower())
            if len(term) > 2 and term not in _PREREQUISITE_STOPWORDS}


def _normalized_skill_statement(statement: str) -> str:
    """Conservative deterministic identity for punctuation/case duplicates."""
    return " ".join(re.findall(r"[a-z0-9]+", statement.casefold()))


def _normalized_item_prompt(prompt: str) -> str:
    return " ".join(prompt.casefold().split())


def _candidate_skills(query: str, skills: list[dict], *, limit: int = 40) -> list[dict]:
    terms = _skill_terms(query)
    ranked = []
    for skill in skills:
        skill_terms = _skill_terms(skill.get("statement", ""))
        overlap = len(terms & skill_terms)
        ranked.append(((-overlap, skill["id"]), skill))
    ranked.sort(key=lambda value: value[0])
    return [skill for _, skill in ranked[:limit]]


def _prerequisite_pairs(skills: list[dict], skill_resources: dict[str, set[str]],
                        *, limit_per_skill: int = 8) -> list[tuple[dict, dict]]:
    """Retrieve bounded semantic candidates without using curriculum order as evidence."""
    by_id = {skill["id"]: skill for skill in skills}
    term_index: dict[str, set[str]] = defaultdict(set)
    terms_by_skill = {}
    for skill in skills:
        terms = _skill_terms(skill["statement"])
        terms_by_skill[skill["id"]] = terms
        for term in terms:
            term_index[term].add(skill["id"])
    selected: set[tuple[str, str]] = set()
    for skill in skills:
        scores: Counter[str] = Counter()
        for term in terms_by_skill[skill["id"]]:
            for candidate in term_index[term]:
                if candidate != skill["id"]:
                    scores[candidate] += 1
        same_resource = {candidate for candidate, resources in skill_resources.items()
                         if candidate != skill["id"] and resources & skill_resources.get(skill["id"], set())}
        for candidate in same_resource:
            scores[candidate] += 1
        ranked = sorted(scores, key=lambda candidate: (-scores[candidate], candidate))[:limit_per_skill]
        for candidate in ranked:
            selected.add(tuple(sorted((skill["id"], candidate))))
    return [(by_id[left], by_id[right]) for left, right in sorted(selected)]


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, values: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in values), encoding="utf-8")


def _write_checksums(root: Path) -> None:
    rows = []
    for path in sorted(item for item in root.rglob("*") if item.is_file() and item.name != "checksums.sha256"):
        rows.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}")
    (root / "checksums.sha256").write_text("\n".join(rows) + "\n", encoding="utf-8")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class CourseBuild:
    path: Path
    status: str
    metrics: dict


class AdaptiveCourseCompiler:
    """Compile a licensed corpus into a deterministic draft serving release."""

    def compile(self, spec: ProjectSpec, output: str | Path, inference) -> CourseBuild:
        output = Path(output)
        inventory = SourceInventory().inspect(spec.sources)
        if not inventory.release_allowed:
            raise ValueError("source licensing gate failed")
        inference_identity = (inference.release_identity() if hasattr(inference, "release_identity")
                              else {"provider": type(inference).__name__,
                                    "policy_version": getattr(inference, "policy_version", "unknown"),
                                    "production_capable": False, "roles": {}})
        build_fingerprint = hashlib.sha256(json.dumps({
            "project": spec.to_dict(),
            "sources": sorted(row.get("sha256") for row in inventory.records),
            "compiler_schema": "adaptive-compiler:v10",
            "inference": inference_identity,
        }, sort_keys=True).encode()).hexdigest()
        if output.exists():
            manifest = json.loads((output / "release_manifest.json").read_text(encoding="utf-8"))
            if manifest.get("build_fingerprint") != build_fingerprint:
                raise ValueError("existing release was built from different source or configuration bytes")
            return CourseBuild(output, manifest["release_status"], manifest["counts"])
        parser = SourceParser()
        course_id = f"content:course:{spec.project_id}"
        nodes = [{"id": course_id, "type": "course", "title": spec.title, "status": "accepted"}]
        edges: list[dict] = []
        evidence: list[dict] = []
        skills: list[dict] = []
        qmatrix: list[dict] = []
        scoring_specs: list[dict] = []
        review: list[dict] = []
        objective_records: list[dict] = []
        exclusions: list[dict] = []
        dedupe_decisions: list[dict] = []
        skill_resource: dict[str, tuple[str, list[str]]] = {}
        skill_resources: dict[str, set[str]] = defaultdict(set)
        for source_index, source in enumerate(spec.sources, 1):
            path = Path(source["path"]).expanduser().resolve()
            parsed = parser.parse(path)
            if not parsed.title.strip() or len(parsed.title) > 500:
                raise ValueError(f"source title must contain 1..500 characters: {path}")
            if any(not item.get("prompt") or len(item["prompt"]) > 4000 for item in parsed.items):
                raise ValueError(f"source contains an empty or overlong assessment prompt: {path}")
            resource_id = f"content:resource:{spec.project_id}:{source_index}"
            source_sha256 = next(row["sha256"] for row in inventory.records if row["location"] == str(path))
            if _file_sha256(path) != source_sha256:
                raise ValueError(f"source changed while the build was reading it: {path}")
            source_evidence = build_evidence_records(
                spec.project_id, source_index, parsed, source_path=str(path),
                source_sha256=source_sha256, license_name=source["license"],
            )
            if len(source_evidence) > MAX_EVIDENCE_BLOCKS_PER_SOURCE:
                raise ValueError(
                    f"source has {len(source_evidence)} semantic blocks; split it into smaller files "
                    f"(maximum {MAX_EVIDENCE_BLOCKS_PER_SOURCE} per source)")
            evidence.extend(source_evidence)
            resource_node = {"id": resource_id, "type": "resource", "title": parsed.title,
                             "evidence_ids": [], "status": "accepted"}
            nodes.append(resource_node)
            edges.append({"id": _id("edge", course_id + resource_id), "relation": "contains",
                          "source": course_id, "target": resource_id, "review_status": "accepted"})
            objective_entries: dict[str, list[dict]] = {}
            objectives = list(parsed.objectives)
            objective_origin = "source-stated"
            if objectives:
                for objective in objectives:
                    objective_entries[objective] = retrieve_evidence(objective, source_evidence)
            else:
                for start in range(0, len(source_evidence), OBJECTIVE_EVIDENCE_BATCH_SIZE):
                    batch = source_evidence[start:start + OBJECTIVE_EVIDENCE_BATCH_SIZE]
                    inferred = inference.infer("objective", {
                        "title": parsed.title, "evidence_records": batch,
                        "batch": {"start": start, "size": len(batch),
                                  "total_blocks": len(source_evidence)},
                    }, role="worker")["objectives"]
                    for objective in inferred:
                        statement = objective.strip()
                        if statement:
                            existing = objective_entries.setdefault(statement, [])
                            existing.extend(row for row in batch if row["id"] not in
                                            {value["id"] for value in existing})
                objectives = list(objective_entries)
                objective_origin = "luna-medium-inferred"
            if (not objectives or len(objectives) > MAX_OBJECTIVES_PER_SOURCE
                    or any(not isinstance(value, str) or not 3 <= len(value.strip()) <= 500
                           for value in objectives)):
                raise ValueError(f"source produced an invalid objective count: {len(objectives)}")
            source_skills = []
            for objective in objectives:
                selected_evidence = objective_entries[objective]
                selected_ids = [row["id"] for row in selected_evidence]
                resource_node["evidence_ids"] = sorted(set(resource_node["evidence_ids"] + selected_ids))
                objective_id = _id("objective", resource_id + objective)
                objective_records.append({"id": objective_id, "statement": objective,
                    "origin": objective_origin, "resource_id": resource_id,
                    "evidence_ids": selected_ids})
                proposal = None
                judgment = None
                review_row = None
                for skill_attempt in range(1, 4):
                    if proposal is None:
                        proposal = inference.infer("skill", {"objective": objective,
                            "evidence_records": selected_evidence}, role="worker")
                    else:
                        proposal = inference.infer("skill-remediation", {
                            "objective": objective, "current": proposal,
                            "qualification_feedback": judgment,
                            "evidence_records": selected_evidence,
                            "instruction": "Repair the rejected proposal into one evidence-faithful, observable capability."},
                            role="worker")
                    judgment = inference.infer("skill-review", {"proposal": proposal, "objective": objective,
                        "evidence_records": selected_evidence}, role="judge")
                    if not _accepted(judgment):
                        judgment = inference.infer("skill-adjudication", {"proposal": proposal, "judgment": judgment,
                            "objective": objective, "evidence_records": selected_evidence}, role="adjudicator")
                    review_row = {"assertion_type": "skill", "proposal": proposal, "judgment": judgment,
                                  "evidence_ids": selected_ids, "objective": objective,
                                  "objective_id": objective_id, "attempt": skill_attempt,
                                  "active": _accepted(judgment)}
                    review.append(review_row)
                    if _accepted(judgment):
                        break
                    review_row["active"] = False
                    review_row["superseded"] = skill_attempt < 3
                if not judgment or not _accepted(judgment):
                    exclusions.append({"type": "objective", "id": objective_id,
                                       "reason": "skill_proposal_not_accepted",
                                       "evidence_ids": selected_ids})
                    continue
                normalized_statement = _normalized_skill_statement(proposal["statement"])
                existing_skill = next((row for row in skills
                                       if _normalized_skill_statement(row["statement"]) == normalized_statement), None)
                dedupe_unresolved = False
                if existing_skill is None and skills:
                    dedupe_candidates = _candidate_skills(proposal["statement"], skills, limit=8)
                    dedupe_proposal = inference.infer("dedupe", {"proposed_skill": proposal,
                        "candidate_skills": dedupe_candidates,
                        "candidate_skill_ids": [row["id"] for row in dedupe_candidates],
                        "evidence_records": selected_evidence}, role="worker")
                    dedupe_judgment = inference.infer("dedupe-review", {
                        "proposal": dedupe_proposal, "proposed_skill": proposal,
                        "candidate_skills": dedupe_candidates,
                        "evidence_records": selected_evidence}, role="judge")
                    dedupe_adjudication = None
                    if dedupe_proposal.get("decision") == "merge" or not _accepted(dedupe_judgment):
                        dedupe_adjudication = inference.infer("dedupe-adjudication", {
                            "proposal": dedupe_proposal, "judgment": dedupe_judgment,
                            "proposed_skill": proposal, "candidate_skills": dedupe_candidates,
                            "evidence_records": selected_evidence}, role="adjudicator")
                    authority = dedupe_adjudication or dedupe_judgment
                    canonical = next((row for row in dedupe_candidates
                                      if row["id"] == dedupe_proposal.get("canonical_skill_id")), None)
                    merge_authorized = (dedupe_proposal.get("decision") == "merge"
                                        and canonical is not None and _accepted(authority))
                    final_dedupe = "merge" if merge_authorized else (
                        "distinct" if dedupe_proposal.get("decision") == "distinct"
                        and _accepted(authority) else "unresolved")
                    dedupe_decisions.append({"method": "luna-sol-reviewed",
                        "decision": final_dedupe, "proposed_statement": proposal["statement"],
                        "canonical_skill_id": canonical["id"] if merge_authorized else None,
                        "evidence_ids": selected_ids, "worker_proposal": dedupe_proposal,
                        "judge": dedupe_judgment, "adjudicator": dedupe_adjudication})
                    if merge_authorized:
                        existing_skill = canonical
                    dedupe_unresolved = final_dedupe == "unresolved"
                if dedupe_unresolved:
                    review_row["active"] = False
                    review_row["superseded"] = True
                    exclusions.append({"type": "objective", "id": objective_id,
                                       "reason": "skill_deduplication_unresolved",
                                       "evidence_ids": selected_ids})
                    continue
                skill_id = existing_skill["id"] if existing_skill else _id("skill", proposal["statement"])
                if existing_skill is None:
                    skill = {"id": skill_id, "type": "skill", "statement": proposal["statement"],
                             "action": proposal["action"], "object": proposal["object"],
                             "conditions": proposal["conditions"], "representations": proposal["representations"],
                             "evidence_ids": selected_ids, "status": "accepted"}
                    skills.append(skill); nodes.append(dict(skill))
                else:
                    existing_skill["evidence_ids"] = sorted(set(existing_skill["evidence_ids"] + selected_ids))
                    skill_node = next(row for row in nodes if row.get("id") == skill_id)
                    skill_node["evidence_ids"] = existing_skill["evidence_ids"]
                    review_row["active"] = False
                    review_row["duplicate_of"] = skill_id
                    if not any(row.get("proposed_statement") == proposal["statement"]
                               and row.get("canonical_skill_id") == skill_id for row in dedupe_decisions):
                        dedupe_decisions.append({"method": "deterministic-normalized-exact",
                            "decision": "merge", "proposed_statement": proposal["statement"],
                            "canonical_skill_id": skill_id, "evidence_ids": selected_ids,
                            "worker_proposal": None, "judge": None, "adjudicator": None})
                if skill_id not in source_skills:
                    source_skills.append(skill_id)
                skill_resource.setdefault(skill_id, (resource_id, selected_ids))
                skill_resources[skill_id].add(resource_id)
                teaches_id = _id("edge", resource_id + skill_id + "teaches")
                existing_teaches = next((edge for edge in edges if edge.get("id") == teaches_id), None)
                if existing_teaches:
                    existing_teaches["evidence"] = sorted(set(existing_teaches.get("evidence", []) + selected_ids))
                else:
                    edges.append({"id": teaches_id, "relation": "teaches",
                                  "source": resource_id, "target": skill_id, "mapping_role": "primary",
                                  "evidence": selected_ids, "review_status": "accepted"})
            for item_index, item in enumerate(parsed.items, 1):
                if not source_skills:
                    continue
                item_id = f"item:{spec.project_id}:{source_index}:{item_index}"
                if any(row.get("type") == "item"
                       and _normalized_item_prompt(row.get("prompt", ""))
                       == _normalized_item_prompt(item["prompt"]) for row in nodes):
                    item_evidence = retrieve_evidence(item["prompt"], source_evidence)
                    item_evidence_ids = [row["id"] for row in item_evidence]
                    resource_node["evidence_ids"] = sorted(set(
                        resource_node["evidence_ids"] + item_evidence_ids))
                    exclusions.append({"type": "item", "id": item_id,
                                       "reason": "duplicate_prompt",
                                       "evidence_ids": item_evidence_ids})
                    continue
                nodes.append({"id": item_id, "type": "item", "title": f"Item {source_index}.{item_index}",
                              "prompt": item["prompt"], "status": "accepted"})
                edges.append({"id": _id("edge", resource_id + item_id), "relation": "contains",
                              "source": resource_id, "target": item_id, "review_status": "accepted"})
                item_evidence = retrieve_evidence(item["prompt"], source_evidence)
                item_evidence_ids = [row["id"] for row in item_evidence]
                resource_node["evidence_ids"] = sorted(set(resource_node["evidence_ids"] + item_evidence_ids))
                source_skill_rows = [skill for skill in skills if skill["id"] in source_skills]
                candidates = _candidate_skills(item["prompt"], source_skill_rows)
                candidate_ids = [skill["id"] for skill in candidates]
                mapping = inference.infer("mapping", {"item": item, "candidate_skills": candidates,
                    "candidate_skill_ids": candidate_ids, "evidence_records": item_evidence}, role="worker")
                judgment = inference.infer("mapping-review", {"item": item, "mapping": mapping,
                    "candidate_skills": candidates, "evidence_records": item_evidence}, role="judge")
                if not _accepted(judgment):
                    judgment = inference.infer("mapping-adjudication", {"item": item, "mapping": mapping,
                        "judgment": judgment, "candidate_skills": candidates,
                        "evidence_records": item_evidence}, role="adjudicator")
                mapped_skill = next((row for row in candidates if row["id"] == mapping.get("skill_id")), None)
                mapping_assertion = {"item_id": item_id, "prompt": item["prompt"],
                    "skill_id": mapping.get("skill_id"),
                    "skill_statement": mapped_skill.get("statement") if mapped_skill else "",
                    "mapping_role": "primary"}
                mapping_review = {"assertion_type": "mapping", "proposal": mapping_assertion,
                                  "judgment": judgment, "evidence_ids": item_evidence_ids,
                                  "active": _accepted(judgment) and mapping.get("skill_id") in candidate_ids}
                review.append(mapping_review)
                if not _accepted(judgment):
                    exclusions.append({"type": "item", "id": item_id,
                                       "reason": "mapping_not_accepted",
                                       "evidence_ids": item_evidence_ids})
                    nodes[:] = [row for row in nodes if row.get("id") != item_id]
                    edges[:] = [row for row in edges if row.get("target") != item_id]
                    continue
                if mapping["skill_id"] not in candidate_ids:
                    exclusions.append({"type": "item", "id": item_id,
                                       "reason": "mapping_endpoint_not_permitted",
                                       "evidence_ids": item_evidence_ids})
                    nodes[:] = [row for row in nodes if row.get("id") != item_id]
                    edges[:] = [row for row in edges if row.get("target") != item_id]
                    continue
                edge_id = _id("edge", item_id + mapping["skill_id"] + "assesses")
                edges.append({"id": edge_id, "relation": "assesses", "source": item_id,
                              "target": mapping["skill_id"], "mapping_role": "primary",
                              "evidence": item_evidence_ids, "review_status": "accepted"})
                qmatrix.append({"item_id": item_id, "skill_id": mapping["skill_id"],
                                "edge_id": edge_id, "mapping_role": "primary", "q": 1})
                scoring_spec = None; scoring_judgment = None; complete_scoring = False
                scoring_feedback = None; prior_scoring = None
                expected = " ".join(str(item.get("expected_answer") or "").casefold().split())
                for scoring_attempt in range(1, 4):
                    scoring_proposal = inference.infer("scoring", {"item": item,
                        "skill": mapped_skill, "current": prior_scoring,
                        "qualification_feedback": scoring_feedback,
                        "generation_attempt": scoring_attempt,
                        "evidence_records": item_evidence,
                        "instruction": "Do not change the source prompt. Preserve a source-explicit answer as an accepted answer."},
                        role="worker")
                    scoring_spec = {"schema_version": "adaptive-scoring-spec:v1", "item_id": item_id,
                        "scorer_type": scoring_proposal["scorer_type"],
                        "acceptable_answers": scoring_proposal["acceptable_answers"],
                        "worked_solution": scoring_proposal["worked_solution"],
                        "rubric": scoring_proposal["rubric"],
                        "provenance": "luna-medium-generated-from-source-item",
                        "parameter_status": "provisional", "review_status": "accepted"}
                    scoring_judgment = inference.infer("scoring-review", {"item": item,
                        "scoring_spec": scoring_spec, "evidence_records": item_evidence}, role="judge")
                    if not _accepted(scoring_judgment):
                        scoring_judgment = inference.infer("scoring-adjudication", {
                            "item": item, "scoring_spec": scoring_spec, "judgment": scoring_judgment,
                            "evidence_records": item_evidence,
                        }, role="adjudicator")
                    acceptable = {" ".join(value.casefold().split())
                                  for value in scoring_spec["acceptable_answers"]}
                    complete_scoring = bool(scoring_spec["acceptable_answers"]
                                            and scoring_spec["worked_solution"] and scoring_spec["rubric"]
                                            and (not expected or expected in acceptable))
                    scoring_review = {"assertion_type": "scoring_item", "proposal": scoring_spec,
                        "judgment": scoring_judgment, "evidence_ids": item_evidence_ids,
                        "attempt": scoring_attempt,
                        "active": _accepted(scoring_judgment) and complete_scoring}
                    review.append(scoring_review)
                    if scoring_review["active"]:
                        break
                    scoring_review["superseded"] = scoring_attempt < 3
                    prior_scoring = scoring_spec
                    scoring_feedback = (scoring_judgment if not _accepted(scoring_judgment) else
                        {"decision": "reject", "confidence": 1.0,
                         "rationale": "contract omitted required source answer or complete scoring fields",
                         "replacement": None, "critical_error": True})
                if _accepted(scoring_judgment) and complete_scoring:
                    scoring_specs.append(scoring_spec)
                else:
                    exclusions.append({"type": "item", "id": item_id,
                                       "reason": "scoring_contract_not_accepted",
                                       "evidence_ids": item_evidence_ids})
                    mapping_review["active"] = False
                    qmatrix[:] = [row for row in qmatrix if row["item_id"] != item_id]
                    nodes[:] = [row for row in nodes if row.get("id") != item_id]
                    edges[:] = [row for row in edges if row.get("id") != edge_id
                                and row.get("target") != item_id]
        mapped_counts = {skill["id"]: 0 for skill in skills}
        for row in qmatrix:
            mapped_counts[row["skill_id"]] += 1
        generated_sequence = 0
        for skill in skills:
            generation_attempt = 0
            repair_current = None
            repair_feedback = None
            while mapped_counts[skill["id"]] < 2 and generation_attempt < 6:
                generation_attempt += 1
                generated_sequence += 1
                variant = mapped_counts[skill["id"]] + 1
                skill_evidence = [row for row in evidence if row["id"] in skill["evidence_ids"]]
                if repair_current is None:
                    proposal = inference.infer("item", {"skill": skill, "variant": variant,
                        "generation_attempt": generation_attempt,
                        "evidence_records": skill_evidence}, role="worker")
                else:
                    proposal = inference.infer("item-remediation", {"skill": skill,
                        "current": repair_current, "qualification_feedback": repair_feedback,
                        # Keep advancing the requested form even when a prior
                        # proposal was rejected or duplicated an existing item.
                        # Otherwise deterministic workers can retry the same
                        # unusable prompt for the whole bounded loop.
                        "variant": variant + generation_attempt - 1,
                        "generation_attempt": generation_attempt, "evidence_records": skill_evidence,
                        "instruction": "Repair the exact rejected item. Keep one atomic skill, align every scoring criterion, and do not transfer claims from a different example or scenario."}, role="worker")
                judgment = inference.infer("item-review", {"skill": skill, "item": proposal,
                    "evidence_records": skill_evidence}, role="judge")
                if not _accepted(judgment):
                    judgment = inference.infer("item-adjudication", {"skill": skill, "item": proposal,
                        "judgment": judgment, "evidence_records": skill_evidence}, role="adjudicator")
                scoring_review = {"assertion_type": "scoring_item", "proposal": proposal,
                                  "judgment": judgment, "evidence_ids": skill["evidence_ids"],
                                  "active": _accepted(judgment)}
                review.append(scoring_review)
                if not _accepted(judgment):
                    repair_current, repair_feedback = proposal, judgment
                    continue
                if any(row.get("type") == "item"
                       and _normalized_item_prompt(row.get("prompt", ""))
                       == _normalized_item_prompt(proposal["prompt"]) for row in nodes):
                    scoring_review["active"] = False
                    scoring_review["superseded"] = True
                    repair_current = proposal
                    repair_feedback = {"decision": "reject", "confidence": 1.0,
                        "rationale": "duplicate assessment prompt", "replacement": None,
                        "critical_error": True}
                    continue
                item_id = f"item:{spec.project_id}:generated:{generated_sequence}"
                resource_id, _ = skill_resource[skill["id"]]
                evidence_ids = skill["evidence_ids"]
                mapping_proposal = {"item_id": item_id, "prompt": proposal["prompt"],
                    "skill_id": skill["id"], "skill_statement": skill["statement"],
                    "mapping_role": "primary"}
                mapping_judgment = inference.infer("mapping-review", {"item": mapping_proposal,
                    "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                    "candidate_skills": [skill], "evidence_records": skill_evidence}, role="judge")
                if not _accepted(mapping_judgment):
                    mapping_judgment = inference.infer("mapping-adjudication", {"item": mapping_proposal,
                        "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                        "judgment": mapping_judgment, "candidate_skills": [skill],
                        "evidence_records": skill_evidence}, role="adjudicator")
                review.append({"assertion_type": "mapping", "proposal": mapping_proposal,
                    "judgment": mapping_judgment, "evidence_ids": evidence_ids,
                    "active": _accepted(mapping_judgment)})
                if not _accepted(mapping_judgment):
                    scoring_review["active"] = False
                    scoring_review["superseded"] = True
                    repair_current, repair_feedback = proposal, mapping_judgment
                    continue
                nodes.append({"id": item_id, "type": "item", "title": f"Generated check {generated_sequence}",
                              "prompt": proposal["prompt"], "status": "accepted", "generated": True})
                edges.append({"id": _id("edge", resource_id + item_id), "relation": "contains",
                              "source": resource_id, "target": item_id, "review_status": "accepted"})
                edge_id = _id("edge", item_id + skill["id"] + "assesses")
                edges.append({"id": edge_id, "relation": "assesses", "source": item_id,
                              "target": skill["id"], "mapping_role": "primary", "evidence": evidence_ids,
                              "review_status": "accepted", "provenance": "luna-medium-generated"})
                qmatrix.append({"item_id": item_id, "skill_id": skill["id"], "edge_id": edge_id,
                                "mapping_role": "primary", "q": 1})
                scoring_specs.append({"schema_version": "adaptive-scoring-spec:v1", "item_id": item_id,
                                      "scorer_type": proposal["scorer_type"],
                                      "acceptable_answers": proposal["acceptable_answers"],
                                      "worked_solution": proposal["worked_solution"], "rubric": proposal["rubric"],
                                      "provenance": "luna-medium-generated", "parameter_status": "provisional",
                                      "review_status": "accepted"})
                mapped_counts[skill["id"]] += 1
                repair_current = repair_feedback = None
        requirement_groups: list[dict] = []
        for left, right in _prerequisite_pairs(skills, skill_resources):
            pair_evidence_ids = sorted(set(left["evidence_ids"] + right["evidence_ids"]))
            pair_evidence = [row for row in evidence if row["id"] in pair_evidence_ids]
            proposal = inference.infer("prerequisite", {
                "left": left, "right": right,
                "evidence_records": pair_evidence,
                "warning": "Curriculum order is not evidence of a hard prerequisite. Reject unless mathematical or conceptual necessity is supported.",
            }, role="worker")
            judgment = inference.infer("prerequisite-review", {"proposal": proposal,
                "evidence_records": pair_evidence}, role="judge")
            if not _accepted(judgment):
                judgment = inference.infer("prerequisite-adjudication", {"proposal": proposal,
                    "judgment": judgment, "evidence_records": pair_evidence}, role="adjudicator")
            endpoints_valid = ({proposal.get("dependent_skill_id"), proposal.get("prerequisite_skill_id")}
                               == {left["id"], right["id"]}
                               and proposal.get("dependent_skill_id") != proposal.get("prerequisite_skill_id"))
            cited = set(proposal.get("evidence_ids", []))
            evidence_valid = (proposal.get("classification") == "reject"
                              or bool(cited) and cited <= set(pair_evidence_ids))
            active = _accepted(judgment) and endpoints_valid and evidence_valid
            review.append({"assertion_type": "prerequisite", "proposal": proposal,
                           "judgment": judgment, "evidence_ids": pair_evidence_ids,
                           "candidate_skill_ids": [left["id"], right["id"]],
                           "active": active})
            if not active or proposal["classification"] == "reject":
                continue
            mode = "any_of" if proposal["classification"] == "alternative" else "all_of"
            strength = "soft" if proposal["classification"] == "soft" else "hard"
            existing = next((row for row in requirement_groups
                             if row["dependent_skill_id"] == proposal["dependent_skill_id"]
                             and row["mode"] == mode and row["strength"] == strength), None)
            if existing:
                existing["member_skill_ids"] = sorted(set(existing["member_skill_ids"] + [proposal["prerequisite_skill_id"]]))
                existing["evidence_ids"] = sorted(set(existing["evidence_ids"] + proposal["evidence_ids"]))
            else:
                requirement_groups.append({"id": _id("requirement-group", proposal["dependent_skill_id"] + mode + strength),
                    "dependent_skill_id": proposal["dependent_skill_id"], "mode": mode,
                    "member_skill_ids": [proposal["prerequisite_skill_id"]], "strength": strength,
                    "evidence_ids": proposal["evidence_ids"], "review_status": "accepted",
                    "provenance": "luna-medium-proposed:sol-reviewed"})
        referenced_evidence_ids = set()
        for collection in (nodes, edges, objective_records, review, requirement_groups,
                           dedupe_decisions):
            for row in collection:
                referenced_evidence_ids.update(row.get("evidence_ids", []))
                referenced_evidence_ids.update(row.get("evidence", []))
        for row in exclusions:
            referenced_evidence_ids.update(row.get("evidence_ids", []))
        evidence = [row for row in evidence if row["id"] in referenced_evidence_ids]
        metrics = {"nodes": len(nodes), "edges": len(edges), "evidence": len(evidence),
                   "skills": len(skills), "items": sum(row["type"] == "item" for row in nodes),
                   "qmatrix_entries": len(qmatrix)}
        _write_jsonl(output / "graph" / "nodes.jsonl", sorted(nodes, key=lambda row: row["id"]))
        _write_jsonl(output / "graph" / "edges.jsonl", sorted(edges, key=lambda row: row["id"]))
        _write_jsonl(output / "graph" / "evidence.jsonl", evidence)
        _write_jsonl(output / "graph" / "skills.jsonl", skills)
        _write_jsonl(output / "qmatrix" / "primary_q_matrix.jsonl", qmatrix)
        _write_jsonl(output / "psychometrics" / "scoring_specs.jsonl", scoring_specs)
        _write_jsonl(output / "psychometrics" / "skill_mastery_priors.jsonl", [
            {"skill_id": skill["id"], "distribution": "beta", "alpha": 1.0, "beta": 1.0,
             "parameter_status": "provisional"} for skill in skills
        ])
        _write_json(output / "psychometrics" / "model_spec.json", {
            "schema_version": "adaptive-model:v1", "status": "provisional",
            "mastery_model": "beta-bernoulli", "ability_model": None,
            "empirical_reliability": None, "dif_status": "not_tested",
        })
        _write_jsonl(output / "audit" / "model_reviews.jsonl", review)
        _write_jsonl(output / "audit" / "objectives.jsonl", objective_records)
        _write_jsonl(output / "audit" / "exclusions.jsonl", exclusions)
        _write_jsonl(output / "audit" / "dedupe_decisions.jsonl", dedupe_decisions)
        _write_jsonl(output / "prerequisites" / "requirement_groups.jsonl", requirement_groups)
        _write_json(output / "audit" / "source_inventory.json", inventory.to_dict())
        manifest = {"schema_version": "adaptive-serving-release:v2", "project_id": spec.project_id,
                    "compiler_schema": "adaptive-compiler:v10",
                    "title": spec.title, "subject": spec.subject, "language": spec.language,
                    "release_status": "draft", "release_claim": "low-stakes-provisional",
                    "model_roles": spec.model_roles, "counts": metrics, "licenses": {
                        "software": "MIT", "annotations": spec.annotation_license,
                        "sources": sorted({str(row.get("license")) for row in spec.sources})},
                    "source_fingerprints": sorted(row.get("sha256") for row in inventory.records),
                    "build_fingerprint": build_fingerprint, "inference": inference_identity}
        _write_json(output / "release_manifest.json", manifest)
        _write_checksums(output)
        return CourseBuild(output, "draft", metrics)
