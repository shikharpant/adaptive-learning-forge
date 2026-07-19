from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

from .compiler import _candidate_skills, _id, _write_checksums, _write_json, _write_jsonl
from .evidence import nested_evidence_ids


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _accepted(judgment: dict) -> bool:
    if not isinstance(judgment, dict): return False
    try: confidence = float(judgment.get("confidence", 0))
    except (TypeError, ValueError): return False
    return (judgment.get("decision") == "accept" and math.isfinite(confidence)
            and confidence >= .90 and not judgment.get("critical_error", False))


class RemediationRunner:
    """Repair failed qualification assertions without mutating the input release."""

    FAMILY_ASSERTION = {
        "skills": "skill", "mappings": "mapping", "scoring_items": "scoring_item",
        "assessment_items": "scoring_item",
        "prerequisites": "prerequisite",
    }

    def remediate(self, release: str | Path, output: str | Path, inference, *, round_number: int) -> dict:
        release, output = Path(release), Path(output)
        if output.exists():
            raise ValueError(f"remediation output exists: {output}")
        shutil.copytree(release, output)
        manifest_path = output / "release_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        audit_path = output / "audit/sol_high_qualification.jsonl"
        # Draft coverage remediation runs before the blind qualification audit.
        # In that mode there are no failed audit assertions yet; the same
        # evidence-backed replenishment logic below repairs only the serving
        # item-count gate.
        audits = _read_jsonl(audit_path) if audit_path.is_file() else []
        failures = [row for row in audits if not _accepted(row.get("decision", {}))]
        for failure in failures:
            if failure.get("family") == "assessment_items":
                failure["family"] = "scoring_items"
        evidence = {row["id"]: row for row in _read_jsonl(output / "graph/evidence.jsonl")}
        nodes = _read_jsonl(output / "graph/nodes.jsonl")
        skills = _read_jsonl(output / "graph/skills.jsonl")
        edges = _read_jsonl(output / "graph/edges.jsonl")
        qrows = _read_jsonl(output / "qmatrix/primary_q_matrix.jsonl")
        scoring = _read_jsonl(output / "psychometrics/scoring_specs.jsonl")
        priors = _read_jsonl(output / "psychometrics/skill_mastery_priors.jsonl")
        groups = _read_jsonl(output / "prerequisites/requirement_groups.jsonl")
        reviews = _read_jsonl(output / "audit/model_reviews.jsonl")
        resolutions: list[dict] = []
        id_replacements: dict[str, str] = {}
        prior_feedback_path = output / "audit/preparation_feedback.jsonl"
        preparation_feedback = (_read_jsonl(prior_feedback_path)
                                if prior_feedback_path.is_file() else [])
        for failure in failures:
            if failure.get("family") in {"skill_labels", "scoring_contracts"}:
                proposal = failure.get("proposal", {})
                record_id = (proposal.get("skill_id") if failure["family"] == "skill_labels"
                             else proposal.get("item_id"))
                preparation_feedback.append({"family": failure["family"],
                    "record_id": record_id, "decision": failure.get("decision"),
                    "remediation_round": round_number})
                resolutions.append({"family": failure["family"],
                    "outcome": ("regenerate_label" if failure["family"] == "skill_labels"
                                else "regenerate_contract"), "record_id": record_id})

        def prompt_conflict(prompt: str, *, exclude_item_id: str | None = None) -> bool:
            normalized = " ".join(str(prompt).casefold().split())
            return any(row.get("type") == "item" and row.get("id") != exclude_item_id
                       and " ".join(str(row.get("prompt", "")).casefold().split()) == normalized
                       for row in nodes)

        def evidence_for(row: dict) -> list[dict]:
            ids = nested_evidence_ids(row.get("proposal", {}))
            for review in reviews:
                if review.get("proposal") == row.get("proposal"):
                    ids.update(review.get("evidence_ids", []))
            return [evidence[value] for value in sorted(ids) if value in evidence]

        def supersede_review(family: str, proposal: dict) -> None:
            assertion = self.FAMILY_ASSERTION[family]
            for review in reviews:
                if review.get("assertion_type") == assertion and review.get("proposal") == proposal and review.get("active", True):
                    review["active"] = False
                    review["superseded"] = True

        def original_objective(proposal: dict) -> str:
            return next((review.get("objective") for review in reviews
                         if review.get("assertion_type") == "skill"
                         and review.get("proposal") == proposal
                         and review.get("objective")), proposal.get("statement", ""))

        def drop_item(item_id: str, reason: str) -> None:
            item = next((row for row in nodes if row.get("id") == item_id), None)
            prompt = item.get("prompt") if item else None
            nodes[:] = [row for row in nodes if row.get("id") != item_id]
            edges[:] = [row for row in edges
                        if row.get("source") != item_id and row.get("target") != item_id]
            qrows[:] = [row for row in qrows if row.get("item_id") != item_id]
            scoring[:] = [row for row in scoring if row.get("item_id") != item_id]
            for review in reviews:
                proposal = review.get("proposal", {})
                if ((review.get("assertion_type") == "mapping" and proposal.get("item_id") == item_id)
                        or (review.get("assertion_type") == "scoring_item"
                            and (proposal.get("item_id") == item_id
                                 or (prompt and proposal.get("prompt") == prompt)))):
                    review["active"] = False
            resolutions.append({"family": "scoring_items", "outcome": "excluded_for_regeneration",
                                "item_id": item_id, "reason": reason})

        def requirement_shape(classification: str) -> tuple[str, str] | None:
            if classification == "alternative": return "any_of", "hard"
            if classification == "hard": return "all_of", "hard"
            if classification == "soft": return "all_of", "soft"
            return None

        def remove_requirement(proposal: dict) -> None:
            shape = requirement_shape(str(proposal.get("classification")))
            if not shape: return
            dependent = id_replacements.get(proposal.get("dependent_skill_id"),
                                            proposal.get("dependent_skill_id"))
            member = id_replacements.get(proposal.get("prerequisite_skill_id"),
                                         proposal.get("prerequisite_skill_id"))
            for group in list(groups):
                if (group.get("dependent_skill_id") == dependent
                        and (group.get("mode"), group.get("strength")) == shape
                        and member in group.get("member_skill_ids", [])):
                    group["member_skill_ids"] = [value for value in group["member_skill_ids"]
                                                 if value != member]
                    if not group["member_skill_ids"]:
                        groups.remove(group)

        def add_requirement(proposal: dict, permitted_evidence_ids: list[str]) -> bool:
            shape = requirement_shape(str(proposal.get("classification")))
            if not shape: return proposal.get("classification") == "reject"
            dependent = proposal.get("dependent_skill_id")
            member = proposal.get("prerequisite_skill_id")
            skill_ids = {row["id"] for row in skills}
            cited = set(proposal.get("evidence_ids", []))
            if (not dependent or not member or dependent == member
                    or dependent not in skill_ids or member not in skill_ids
                    or not cited or not cited <= set(permitted_evidence_ids)):
                return False
            mode, strength = shape
            group = next((row for row in groups if row.get("dependent_skill_id") == dependent
                          and row.get("mode") == mode and row.get("strength") == strength), None)
            if group:
                group["member_skill_ids"] = sorted(set(group["member_skill_ids"] + [member]))
                group["evidence_ids"] = sorted(set(group.get("evidence_ids", []) + list(cited)))
            else:
                groups.append({"id": _id("requirement-group", dependent + mode + strength),
                    "dependent_skill_id": dependent, "mode": mode,
                    "member_skill_ids": [member], "strength": strength,
                    "evidence_ids": sorted(cited), "review_status": "accepted",
                    "provenance": f"luna-medium-remediated-round-{round_number}"})
            return True

        # Repair skill definitions first so downstream mappings see current IDs.
        for failure in [row for row in failures if row["family"] == "skills"]:
            current = failure["proposal"]
            old = next((row for row in skills if row.get("statement") == current.get("statement")), None)
            if not old:
                continue
            records = evidence_for(failure)
            proposal = inference.infer("skill-remediation", {
                "current": current, "objective": original_objective(current),
                "qualification_feedback": failure["decision"], "evidence_records": records,
                "instruction": "Repair only what the evidence supports; keep one measurable capability.",
            }, role="worker")
            judgment = inference.infer("skill-review", {"proposal": proposal,
                "qualification_feedback": failure["decision"], "evidence_records": records}, role="judge")
            if not _accepted(judgment):
                judgment = inference.infer("skill-adjudication", {"proposal": proposal, "judgment": judgment,
                    "qualification_feedback": failure["decision"], "evidence_records": records}, role="adjudicator")
            supersede_review("skills", current)
            evidence_ids = [row["id"] for row in records] or old.get("evidence_ids", [])
            reviews.append({"assertion_type": "skill", "proposal": proposal, "judgment": judgment,
                            "evidence_ids": evidence_ids, "active": _accepted(judgment),
                            "remediation_round": round_number})
            if not _accepted(judgment):
                resolutions.append({"family": "skills", "outcome": "unresolved", "old_id": old["id"]})
                continue
            new_id = _id("skill", proposal["statement"])
            canonical = next((row for row in skills if row["id"] == new_id and row is not old), None)
            if canonical:
                merge_judgment = inference.infer("skill-merge-adjudication", {
                    "current": old, "canonical": canonical, "replacement": proposal,
                    "qualification_feedback": failure["decision"],
                    "evidence_records": records,
                    "instruction": "Confirm exact mastery-equivalence before merging the revised skill into the existing endpoint."},
                    role="adjudicator")
                if not _accepted(merge_judgment):
                    reviews[-1]["active"] = False
                    resolutions.append({"family": "skills", "outcome": "unresolved",
                                        "old_id": old["id"], "reason": "merge_not_authorized"})
                    continue
                canonical["evidence_ids"] = sorted(set(canonical.get("evidence_ids", []) + evidence_ids))
                replacement = canonical
                skills.remove(old)
                node = next(row for row in nodes if row.get("id") == old["id"])
                nodes.remove(node)
                canonical_node = next(row for row in nodes if row.get("id") == canonical["id"])
                canonical_node["evidence_ids"] = canonical["evidence_ids"]
                resolution_outcome = "merged"
            else:
                replacement = {**old, **{key: proposal[key] for key in
                    ("statement", "action", "object", "conditions", "representations")},
                    "id": new_id, "evidence_ids": evidence_ids, "supersedes": old["id"]}
                skills[skills.index(old)] = replacement
                node = next(row for row in nodes if row.get("id") == old["id"])
                nodes[nodes.index(node)] = dict(replacement)
                resolution_outcome = "revised"
            for edge in edges:
                if edge.get("source") == old["id"]: edge["source"] = new_id
                if edge.get("target") == old["id"]: edge["target"] = new_id
            for row in qrows:
                if row.get("skill_id") == old["id"]: row["skill_id"] = new_id
            for row in priors:
                if row.get("skill_id") == old["id"]: row["skill_id"] = new_id
            for group in groups:
                if group.get("dependent_skill_id") == old["id"]: group["dependent_skill_id"] = new_id
                group["member_skill_ids"] = [new_id if value == old["id"] else value
                                              for value in group.get("member_skill_ids", [])]
            id_replacements[old["id"]] = new_id
            resolutions.append({"family": "skills", "outcome": resolution_outcome, "old_id": old["id"],
                                "new_id": new_id, "feedback": failure["decision"]})
            for qrow in [row for row in qrows if row.get("skill_id") == new_id]:
                item = next(row for row in nodes if row.get("id") == qrow["item_id"])
                mapping_proposal = {"item_id": item["id"], "prompt": item["prompt"],
                    "skill_id": new_id, "skill_statement": replacement["statement"],
                    "mapping_role": "primary"}
                for review in reviews:
                    if (review.get("assertion_type") == "mapping" and review.get("active", True)
                            and review.get("proposal", {}).get("item_id") == item["id"]):
                        review["active"] = False
                        review["superseded"] = True
                mapping_judgment = inference.infer("mapping-review", {"item": item,
                    "mapping": {"skill_id": new_id, "confidence": 1.0},
                    "candidate_skills": [replacement], "evidence_records": records}, role="judge")
                if not _accepted(mapping_judgment):
                    mapping_judgment = inference.infer("mapping-adjudication", {"item": item,
                        "mapping": {"skill_id": new_id, "confidence": 1.0}, "judgment": mapping_judgment,
                        "candidate_skills": [replacement], "evidence_records": records}, role="adjudicator")
                reviews.append({"assertion_type": "mapping", "proposal": mapping_proposal,
                    "judgment": mapping_judgment, "evidence_ids": evidence_ids,
                    "active": _accepted(mapping_judgment), "remediation_round": round_number})
                spec = next(row for row in scoring if row["item_id"] == item["id"])
                scoring_proposal = {"prompt": item["prompt"], "scorer_type": spec["scorer_type"],
                    "acceptable_answers": spec["acceptable_answers"], "worked_solution": spec["worked_solution"],
                    "rubric": spec["rubric"], "confidence": 1.0}
                for review in reviews:
                    if (review.get("assertion_type") == "scoring_item" and review.get("active", True)
                            and (review.get("proposal", {}).get("item_id") == item["id"]
                                 or review.get("proposal", {}).get("prompt") == item["prompt"])):
                        review["active"] = False
                        review["superseded"] = True
                scoring_judgment = inference.infer("item-review", {"skill": replacement,
                    "item": scoring_proposal, "evidence_records": records}, role="judge")
                if not _accepted(scoring_judgment):
                    scoring_judgment = inference.infer("item-adjudication", {"skill": replacement,
                        "item": scoring_proposal, "judgment": scoring_judgment,
                        "evidence_records": records}, role="adjudicator")
                reviews.append({"assertion_type": "scoring_item", "proposal": scoring_proposal,
                    "judgment": scoring_judgment, "evidence_ids": evidence_ids,
                    "active": _accepted(scoring_judgment), "remediation_round": round_number})
                if not (_accepted(mapping_judgment) and _accepted(scoring_judgment)):
                    drop_item(item["id"], "skill_revision_revalidation_failed")

        # A skill wording/ID change invalidates semantic authorizations touching
        # that skill. Re-review the rewritten assertion before retaining its
        # serving requirement-group member.
        if id_replacements:
            for prior_review in list(reviews):
                current = prior_review.get("proposal", {})
                if (prior_review.get("assertion_type") != "prerequisite"
                        or not prior_review.get("active", True)
                        or not ({current.get("dependent_skill_id"), current.get("prerequisite_skill_id")}
                                & set(id_replacements))):
                    continue
                updated = dict(current)
                updated["dependent_skill_id"] = id_replacements.get(
                    current.get("dependent_skill_id"), current.get("dependent_skill_id"))
                updated["prerequisite_skill_id"] = id_replacements.get(
                    current.get("prerequisite_skill_id"), current.get("prerequisite_skill_id"))
                records = [evidence[value] for value in prior_review.get("evidence_ids", [])
                           if value in evidence]
                judgment = inference.infer("prerequisite-review", {"proposal": updated,
                    "qualification_feedback": {"reason": "skill endpoint revised"},
                    "evidence_records": records}, role="judge")
                if not _accepted(judgment):
                    judgment = inference.infer("prerequisite-adjudication", {"proposal": updated,
                        "judgment": judgment, "qualification_feedback": {"reason": "skill endpoint revised"},
                        "evidence_records": records}, role="adjudicator")
                prior_review["active"] = False; prior_review["superseded"] = True
                active = _accepted(judgment) and add_requirement(updated, prior_review.get("evidence_ids", []))
                reviews.append({"assertion_type": "prerequisite", "proposal": updated,
                    "judgment": judgment, "evidence_ids": prior_review.get("evidence_ids", []),
                    "active": active, "remediation_round": round_number})
                if not active:
                    remove_requirement(updated)

        for failure in [row for row in failures if row["family"] == "mappings"]:
            current = failure["proposal"]
            item_id = current.get("item_id")
            item = next((row for row in nodes if row.get("id") == item_id), None)
            if not item:
                continue
            candidates = _candidate_skills(item.get("prompt", ""), skills)
            records = evidence_for(failure)
            proposal = inference.infer("mapping-remediation", {"item": item,
                "candidate_skills": candidates, "candidate_skill_ids": [row["id"] for row in candidates],
                "qualification_feedback": failure["decision"], "evidence_records": records}, role="worker")
            supersede_review("mappings", current)
            selected_skill = next((row for row in skills if row["id"] == proposal.get("skill_id")), None)
            if not selected_skill:
                resolutions.append({"family": "mappings", "outcome": "unresolved", "item_id": item_id})
                continue

            # Mapping failures are often caused by a compound item rather than
            # the wrong catalog endpoint. Repair the assessment and its scoring
            # contract together, then judge the new atomic item against the
            # selected skill before re-reviewing the mapping.
            spec = next(row for row in scoring if row["item_id"] == item_id)
            current_item = {"prompt": item["prompt"], "scorer_type": spec["scorer_type"],
                "acceptable_answers": spec["acceptable_answers"],
                "worked_solution": spec["worked_solution"], "rubric": spec["rubric"],
                "confidence": 1.0}
            repaired_item = inference.infer("item-remediation", {"skill": selected_skill,
                "current": current_item, "qualification_feedback": failure["decision"],
                "evidence_records": records,
                "instruction": "Create one atomic item assessing only the selected skill; align every full-credit answer and rubric criterion."}, role="worker")
            item_judgment = inference.infer("item-review", {"skill": selected_skill,
                "item": repaired_item, "qualification_feedback": failure["decision"],
                "evidence_records": records}, role="judge")
            if not _accepted(item_judgment):
                item_judgment = inference.infer("item-adjudication", {"skill": selected_skill,
                    "item": repaired_item, "judgment": item_judgment,
                    "qualification_feedback": failure["decision"],
                    "evidence_records": records}, role="adjudicator")

            prospective_item = {**item, "prompt": repaired_item.get("prompt", item["prompt"])}
            judgment = inference.infer("mapping-review", {"item": prospective_item,
                "mapping": proposal, "candidate_skills": [selected_skill],
                "qualification_feedback": failure["decision"],
                "evidence_records": records}, role="judge")
            if not _accepted(judgment):
                judgment = inference.infer("mapping-adjudication", {"item": prospective_item,
                    "mapping": proposal, "judgment": judgment,
                    "candidate_skills": [selected_skill],
                    "qualification_feedback": failure["decision"],
                    "evidence_records": records}, role="adjudicator")
            active = (_accepted(item_judgment) and _accepted(judgment)
                      and not prompt_conflict(prospective_item["prompt"], exclude_item_id=item_id))
            new_review_proposal = {"item_id": item_id, "prompt": item.get("prompt"),
                "skill_id": proposal.get("skill_id"), "skill_statement": next((row["statement"] for row in skills
                    if row["id"] == proposal.get("skill_id")), ""), "mapping_role": "primary"}
            new_review_proposal["prompt"] = prospective_item["prompt"]
            reviews.append({"assertion_type": "mapping", "proposal": new_review_proposal,
                            "judgment": judgment, "evidence_ids": [row["id"] for row in records],
                            "active": active, "remediation_round": round_number})
            if active:
                for review in reviews:
                    if (review.get("assertion_type") == "scoring_item" and review.get("active", True)
                            and (review.get("proposal", {}).get("item_id") == item_id
                                 or review.get("proposal", {}).get("prompt") == item["prompt"])):
                        review["active"] = False
                        review["superseded"] = True
                reviews.append({"assertion_type": "scoring_item", "proposal": repaired_item,
                    "judgment": item_judgment, "evidence_ids": [row["id"] for row in records],
                    "active": True, "remediation_round": round_number})
                item["prompt"] = repaired_item["prompt"]
                spec.update({key: repaired_item[key] for key in
                    ("scorer_type", "acceptable_answers", "worked_solution", "rubric")})
                spec["provenance"] = f"luna-medium-remediated-round-{round_number}"
                qrow = next(row for row in qrows if row["item_id"] == item_id)
                qrow["skill_id"] = proposal["skill_id"]
                edge = next(row for row in edges if row.get("id") == qrow["edge_id"])
                edge["target"] = proposal["skill_id"]
                resolutions.append({"family": "mappings", "outcome": "remapped", "item_id": item_id,
                                    "skill_id": proposal["skill_id"], "item_revised": True})
            else:
                drop_item(item_id, "mapping_remediation_failed")

        for failure in [row for row in failures if row["family"] == "scoring_items"]:
            current = failure["proposal"]
            prompt = current.get("prompt")
            item = next((row for row in nodes if (current.get("item_id") and row.get("id") == current["item_id"])
                         or (prompt and row.get("prompt") == prompt)), None)
            if not item:
                continue
            qrow = next((row for row in qrows if row["item_id"] == item["id"]), None)
            skill = next((row for row in skills if qrow and row["id"] == qrow["skill_id"]), None)
            if not skill:
                continue
            records = evidence_for(failure)
            proposal = inference.infer("item-remediation", {"skill": skill, "current": current,
                "qualification_feedback": failure["decision"], "evidence_records": records,
                "instruction": "Correct factual scope and every scoring criterion; do not exceed evidence."}, role="worker")
            judgment = inference.infer("item-review", {"skill": skill, "item": proposal,
                "qualification_feedback": failure["decision"], "evidence_records": records}, role="judge")
            if not _accepted(judgment):
                judgment = inference.infer("item-adjudication", {"skill": skill, "item": proposal,
                    "judgment": judgment, "qualification_feedback": failure["decision"],
                    "evidence_records": records}, role="adjudicator")
            prospective_item = {**item, "prompt": proposal.get("prompt", item["prompt"])}
            mapping_proposal = {"item_id": item["id"], "prompt": prospective_item["prompt"],
                "skill_id": skill["id"], "skill_statement": skill["statement"],
                "mapping_role": "primary"}
            mapping_judgment = inference.infer("mapping-review", {"item": prospective_item,
                "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                "candidate_skills": [skill], "qualification_feedback": failure["decision"],
                "evidence_records": records}, role="judge")
            if not _accepted(mapping_judgment):
                mapping_judgment = inference.infer("mapping-adjudication", {"item": prospective_item,
                    "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                    "judgment": mapping_judgment, "candidate_skills": [skill],
                    "qualification_feedback": failure["decision"],
                    "evidence_records": records}, role="adjudicator")
            supersede_review("scoring_items", current)
            for prior in reviews:
                if (prior.get("assertion_type") == "mapping" and prior.get("active", True)
                        and prior.get("proposal", {}).get("item_id") == item["id"]):
                    prior["active"] = False
                    prior["superseded"] = True
            active = (_accepted(judgment) and _accepted(mapping_judgment)
                      and not prompt_conflict(prospective_item["prompt"],
                                              exclude_item_id=item["id"]))
            reviews.append({"assertion_type": "scoring_item", "proposal": proposal, "judgment": judgment,
                            "evidence_ids": [row["id"] for row in records], "active": active,
                            "remediation_round": round_number})
            reviews.append({"assertion_type": "mapping", "proposal": mapping_proposal,
                            "judgment": mapping_judgment,
                            "evidence_ids": [row["id"] for row in records], "active": active,
                            "remediation_round": round_number})
            if active:
                item["prompt"] = proposal["prompt"]
                spec = next(row for row in scoring if row["item_id"] == item["id"])
                spec.update({key: proposal[key] for key in
                    ("scorer_type", "acceptable_answers", "worked_solution", "rubric")})
                spec["provenance"] = f"luna-medium-remediated-round-{round_number}"
                resolutions.append({"family": "scoring_items", "outcome": "revised", "item_id": item["id"]})
            else:
                drop_item(item["id"], "scoring_remediation_failed")

        # A rejected non-serving prerequisite proposal needs a corrected audit decision,
        # not a fabricated edge. Serving prerequisite groups remain unchanged unless a
        # later accepted proposal explicitly replaces them.
        for failure in [row for row in failures if row["family"] == "prerequisites"]:
            current = failure["proposal"]
            remove_requirement(current)
            records = evidence_for(failure)
            left = next((row for row in skills if row["id"] == id_replacements.get(
                current.get("dependent_skill_id"), current.get("dependent_skill_id"))), None)
            right = next((row for row in skills if row["id"] == id_replacements.get(
                current.get("prerequisite_skill_id"), current.get("prerequisite_skill_id"))), None)
            if not left or not right:
                resolutions.append({"family": "prerequisites", "outcome": "unresolved",
                                    "classification": current.get("classification"),
                                    "reason": "missing_endpoint"})
                continue
            proposal = inference.infer("prerequisite-remediation", {"left": left, "right": right,
                "qualification_feedback": failure["decision"], "evidence_records": records,
                "warning": "Curriculum order alone is never prerequisite evidence."}, role="worker")
            judgment = inference.infer("prerequisite-review", {"proposal": proposal,
                "qualification_feedback": failure["decision"], "evidence_records": records}, role="judge")
            if not _accepted(judgment):
                judgment = inference.infer("prerequisite-adjudication", {"proposal": proposal,
                    "judgment": judgment, "qualification_feedback": failure["decision"],
                    "evidence_records": records}, role="adjudicator")
            supersede_review("prerequisites", current)
            evidence_ids = [row["id"] for row in records]
            endpoints_valid = ({proposal.get("dependent_skill_id"),
                                proposal.get("prerequisite_skill_id")}
                               == {left["id"], right["id"]}
                               and proposal.get("dependent_skill_id")
                               != proposal.get("prerequisite_skill_id"))
            active = (_accepted(judgment) and endpoints_valid
                      and add_requirement(proposal, evidence_ids))
            reviews.append({"assertion_type": "prerequisite", "proposal": proposal, "judgment": judgment,
                            "evidence_ids": evidence_ids, "active": active,
                            "remediation_round": round_number})
            resolutions.append({"family": "prerequisites",
                "outcome": "reclassified" if active else "unresolved",
                "classification": proposal.get("classification")})

        # Repairs and remaps may reduce a skill below the serving minimum. Fill
        # the gap with fresh, independently reviewed items rather than retaining
        # a semantically invalid migration merely to preserve counts.
        for skill in skills:
            attempts = 0
            starting_item_count = sum(row.get("skill_id") == skill["id"] for row in qrows)
            while sum(row.get("skill_id") == skill["id"] for row in qrows) < 2 and attempts < 6:
                attempts += 1
                skill_records = [evidence[value] for value in skill.get("evidence_ids", [])
                                 if value in evidence]
                proposal = inference.infer("item", {"skill": skill,
                    # Advance the requested variant even when an earlier attempt
                    # is rejected or collides with an existing prompt. Reusing
                    # ``current count + 1`` would retry the same duplicate until
                    # the bounded loop was exhausted.
                    "variant": starting_item_count + attempts,
                    "generation_attempt": attempts, "remediation_round": round_number,
                    "evidence_records": skill_records,
                    "instruction": "Create one new atomic assessment aligned only to this skill; all scoring details must be evidence-supported."}, role="worker")
                judgment = inference.infer("item-review", {"skill": skill, "item": proposal,
                    "evidence_records": skill_records}, role="judge")
                if not _accepted(judgment):
                    judgment = inference.infer("item-adjudication", {"skill": skill,
                        "item": proposal, "judgment": judgment,
                        "evidence_records": skill_records}, role="adjudicator")
                if not _accepted(judgment):
                    continue
                if prompt_conflict(proposal["prompt"]):
                    reviews.append({"assertion_type": "scoring_item", "proposal": proposal,
                        "judgment": judgment, "evidence_ids": skill.get("evidence_ids", []),
                        "active": False, "superseded": True,
                        "remediation_round": round_number})
                    continue
                item_id = _id("item", f"{manifest['project_id']}:{round_number}:{skill['id']}:{attempts}:{proposal['prompt']}")
                mapping_proposal = {"item_id": item_id, "prompt": proposal["prompt"],
                    "skill_id": skill["id"], "skill_statement": skill["statement"],
                    "mapping_role": "primary"}
                mapping_judgment = inference.infer("mapping-review", {"item": mapping_proposal,
                    "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                    "candidate_skills": [skill], "evidence_records": skill_records}, role="judge")
                if not _accepted(mapping_judgment):
                    mapping_judgment = inference.infer("mapping-adjudication", {
                        "item": mapping_proposal,
                        "mapping": {"skill_id": skill["id"], "confidence": proposal.get("confidence", 0)},
                        "judgment": mapping_judgment, "candidate_skills": [skill],
                        "evidence_records": skill_records}, role="adjudicator")
                reviews.append({"assertion_type": "scoring_item", "proposal": proposal,
                    "judgment": judgment, "evidence_ids": skill.get("evidence_ids", []),
                    "active": _accepted(judgment), "remediation_round": round_number})
                reviews.append({"assertion_type": "mapping", "proposal": mapping_proposal,
                    "judgment": mapping_judgment, "evidence_ids": skill.get("evidence_ids", []),
                    "active": _accepted(mapping_judgment), "remediation_round": round_number})
                if not _accepted(mapping_judgment):
                    continue
                resource_id = next((edge["source"] for edge in edges
                                    if edge.get("relation") == "teaches"
                                    and edge.get("target") == skill["id"]), None)
                if not resource_id:
                    continue
                nodes.append({"id": item_id, "type": "item",
                              "title": f"Remediation check {round_number}.{attempts}",
                              "prompt": proposal["prompt"], "status": "accepted", "generated": True})
                edges.append({"id": _id("edge", resource_id + item_id), "relation": "contains",
                              "source": resource_id, "target": item_id, "review_status": "accepted"})
                edge_id = _id("edge", item_id + skill["id"] + "assesses")
                edges.append({"id": edge_id, "relation": "assesses", "source": item_id,
                              "target": skill["id"], "mapping_role": "primary",
                              "evidence": skill.get("evidence_ids", []), "review_status": "accepted",
                              "provenance": f"luna-medium-remediation-round-{round_number}"})
                qrows.append({"item_id": item_id, "skill_id": skill["id"], "edge_id": edge_id,
                              "mapping_role": "primary", "q": 1})
                scoring.append({"schema_version": "adaptive-scoring-spec:v1", "item_id": item_id,
                    "scorer_type": proposal["scorer_type"],
                    "acceptable_answers": proposal["acceptable_answers"],
                    "worked_solution": proposal["worked_solution"], "rubric": proposal["rubric"],
                    "provenance": f"luna-medium-remediation-round-{round_number}",
                    "parameter_status": "provisional", "review_status": "accepted"})
                resolutions.append({"family": "scoring_items", "outcome": "coverage_item_added",
                                    "skill_id": skill["id"], "item_id": item_id})
            if sum(row.get("skill_id") == skill["id"] for row in qrows) < 2:
                resolutions.append({"family": "scoring_items", "outcome": "unresolved",
                                    "skill_id": skill["id"], "reason": "insufficient_practice_items"})

        # Endpoint rewrites and merges can create duplicate logical records.
        # Consolidate them only after every affected assertion has been freshly
        # reviewed, preserving the union of supporting evidence.
        deduplicated_edges: dict[tuple, dict] = {}
        for edge in edges:
            key = (edge.get("relation"), edge.get("source"), edge.get("target"), edge.get("mapping_role"))
            if key in deduplicated_edges:
                prior = deduplicated_edges[key]
                prior["evidence"] = sorted(set(prior.get("evidence", []) + edge.get("evidence", [])))
            else:
                deduplicated_edges[key] = edge
        edges[:] = list(deduplicated_edges.values())
        edge_by_mapping = {(row.get("source"), row.get("target")): row for row in edges
                           if row.get("relation") == "assesses" and row.get("mapping_role") == "primary"}
        deduplicated_q: dict[tuple[str, str], dict] = {}
        for row in qrows:
            key = (row["item_id"], row["skill_id"])
            edge = edge_by_mapping.get(key)
            if edge:
                row["edge_id"] = edge["id"]
                deduplicated_q[key] = row
        qrows[:] = list(deduplicated_q.values())
        priors[:] = list({row["skill_id"]: row for row in priors}.values())
        for group in list(groups):
            group["member_skill_ids"] = sorted(set(value for value in group.get("member_skill_ids", [])
                                                    if value != group.get("dependent_skill_id")))
            if not group["member_skill_ids"]:
                groups.remove(group)
        consolidated_groups: dict[tuple[str, str, str], dict] = {}
        for group in groups:
            key = (group["dependent_skill_id"], group["mode"], group["strength"])
            if key in consolidated_groups:
                prior = consolidated_groups[key]
                prior["member_skill_ids"] = sorted(set(prior["member_skill_ids"] + group["member_skill_ids"]))
                prior["evidence_ids"] = sorted(set(prior.get("evidence_ids", []) + group.get("evidence_ids", [])))
            else:
                group["id"] = _id("requirement-group", "".join(key))
                consolidated_groups[key] = group
        groups[:] = list(consolidated_groups.values())

        # Exactly one active judgment must authorize each serving assertion.
        for assertion in {"skill", "mapping", "scoring_item"}:
            for review in reviews:
                if review.get("assertion_type") == assertion:
                    review["active"] = False
        for skill in skills:
            candidate = next((row for row in reversed(reviews)
                              if row.get("assertion_type") == "skill"
                              and row.get("proposal", {}).get("statement") == skill["statement"]
                              and not row.get("superseded", False)
                              and _accepted(row.get("judgment", {}))), None)
            if candidate: candidate["active"] = True
        item_prompts = {row["id"]: row.get("prompt") for row in nodes if row.get("type") == "item"}
        for qrow in qrows:
            candidate = next((row for row in reversed(reviews)
                              if row.get("assertion_type") == "mapping"
                              and row.get("proposal", {}).get("item_id") == qrow["item_id"]
                              and row.get("proposal", {}).get("skill_id") == qrow["skill_id"]
                              and not row.get("superseded", False)
                              and _accepted(row.get("judgment", {}))), None)
            if candidate: candidate["active"] = True
            candidate = next((row for row in reversed(reviews)
                              if row.get("assertion_type") == "scoring_item"
                              and not row.get("superseded", False)
                              and (row.get("proposal", {}).get("item_id") == qrow["item_id"]
                                   or row.get("proposal", {}).get("prompt") == item_prompts.get(qrow["item_id"]))
                              and _accepted(row.get("judgment", {}))), None)
            if candidate: candidate["active"] = True

        _write_jsonl(output / "graph/nodes.jsonl", sorted(nodes, key=lambda row: row["id"]))
        _write_jsonl(output / "graph/skills.jsonl", sorted(skills, key=lambda row: row["id"]))
        _write_jsonl(output / "graph/edges.jsonl", sorted(edges, key=lambda row: row["id"]))
        _write_jsonl(output / "qmatrix/primary_q_matrix.jsonl", qrows)
        _write_jsonl(output / "psychometrics/scoring_specs.jsonl", scoring)
        _write_jsonl(output / "psychometrics/skill_mastery_priors.jsonl", priors)
        _write_jsonl(output / "prerequisites/requirement_groups.jsonl", groups)
        _write_jsonl(output / "audit/model_reviews.jsonl", reviews)
        if preparation_feedback:
            _write_jsonl(output / "audit/preparation_feedback.jsonl", preparation_feedback)
        _write_jsonl(output / f"audit/remediation_round_{round_number}.jsonl", resolutions)
        shutil.rmtree(output / "catalog/skill-labels-v1", ignore_errors=True)
        shutil.rmtree(output / "contracts/scoring-contracts-v1", ignore_errors=True)
        for private_audit in ("skill_label_reviews.jsonl", "scoring_contract_reviews.jsonl",
                              "sol_high_qualification.jsonl", "model_qualification_report.json"):
            (output / "audit" / private_audit).unlink(missing_ok=True)
        manifest.pop("model_qualification", None)
        manifest.pop("preparation", None)
        manifest["schema_version"] = "adaptive-serving-release:v2"
        manifest["release_status"] = "remediating"
        manifest["release_claim"] = "low-stakes-provisional"
        manifest["remediation_round"] = round_number
        manifest["counts"] = {"nodes": len(nodes), "edges": len(edges), "evidence": len(evidence),
                              "skills": len(skills), "qmatrix_entries": len(qrows),
                              "items": sum(row.get("type") == "item" for row in nodes)}
        _write_json(manifest_path, manifest)
        _write_checksums(output)
        unresolved = sum(row["outcome"] == "unresolved" for row in resolutions)
        return {"round": round_number, "input_failures": len(failures),
                "resolutions": len(resolutions), "unresolved": unresolved,
                "changed": sum(row["outcome"] not in {"unresolved"} for row in resolutions)}
