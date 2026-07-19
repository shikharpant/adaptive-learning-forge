import json
import importlib.util
import os
import platform
import subprocess
import sys
import tempfile
import unittest
import zipfile
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


from adaptive_forge import (
    AdaptiveCourseCompiler,
    PluginPackager,
    ReleaseValidator,
    ProjectSpec,
    RequirementGroup,
    SourceInventory,
    QualificationPolicy,
    ProductionPipeline,
)
from adaptive_forge.inference import FixtureInference
from adaptive_forge.inference import CodexInference
from adaptive_forge.compiler import _write_checksums
from adaptive_forge.qualification import QualificationRunner
from adaptive_forge.remediation import RemediationRunner
from adaptive_forge.skill_labels import SkillLabelReviewer
from adaptive_forge.scoring_contracts import ScoringContractQualifier
from adaptive_forge.sources import SourceParser
from adaptive_forge.downloads import validate_public_https_url
from adaptive_forge.cli import main as forge_main


class AdaptiveForgeContractTests(unittest.TestCase):
    def test_review_labels_creates_complete_immutable_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "reviewed-labels"), root / "draft", FixtureInference())
            output = root / "labelled"
            report = SkillLabelReviewer().review(draft.path, output, FixtureInference())
            skills = [json.loads(line) for line in
                      (draft.path / "graph/skills.jsonl").read_text().splitlines()]
            labels = [json.loads(line) for line in
                      (output / "catalog/skill-labels-v1/labels.jsonl").read_text().splitlines()]

            self.assertTrue(report["complete"])
            self.assertEqual([row["skill_id"] for row in labels],
                             sorted(row["id"] for row in skills))
            self.assertEqual(labels[0]["source_statement"], skills[0]["statement"])
            self.assertEqual(
                labels[0]["source_statement_sha256"],
                __import__("hashlib").sha256(skills[0]["statement"].encode()).hexdigest())
            self.assertEqual(labels[0]["review_status"], "accepted")
            self.assertTrue((output / "catalog/skill-labels-v1/checksums.sha256").is_file())
            with self.assertRaisesRegex(ValueError, "already exists"):
                SkillLabelReviewer().review(draft.path, output, FixtureInference())

    def test_qualify_contracts_disposes_every_primary_item_and_gates_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "qualified-contracts"), root / "draft", FixtureInference())
            SkillLabelReviewer().review(draft.path, root / "labelled", FixtureInference())
            report = ScoringContractQualifier().qualify(
                root / "labelled", root / "prepared", FixtureInference())
            qmatrix = [json.loads(line) for line in
                       (draft.path / "qmatrix/primary_q_matrix.jsonl").read_text().splitlines()]
            contracts = [json.loads(line) for line in
                         (root / "prepared/contracts/scoring-contracts-v1/contracts.jsonl").read_text().splitlines()]
            exclusions = (root / "prepared/contracts/scoring-contracts-v1/exclusions.jsonl").read_text()

            self.assertTrue(report["qualified"], report)
            self.assertEqual([row["item_id"] for row in contracts],
                             sorted(row["item_id"] for row in qmatrix))
            self.assertEqual(exclusions, "")
            self.assertTrue(all(row["schema_version"] == "adaptive-qualified-scoring-contract:v1"
                                for row in contracts))
            self.assertTrue(report["coverage"]["skill_minimum_ready"])
            self.assertTrue(report["coverage"]["diagnostic_trajectories_complete"])
            self.assertTrue(ReleaseValidator().validate(root / "prepared")["valid"])
            audit = QualificationRunner().qualify(
                root / "prepared", root / "audited", FixtureInference())
            self.assertEqual({row["family"] for row in audit["families"]},
                             {"skills", "skill_labels", "mappings", "assessment_items",
                              "scoring_contracts", "prerequisites"})
            self.assertTrue(audit["audit_passed"])
            blind_rows = [json.loads(line) for line in
                          (root / "audited/audit/sol_high_qualification.jsonl")
                          .read_text().splitlines()]
            self.assertTrue(all("generation" not in row["proposal"]
                                and "verification" not in row["proposal"]
                                for row in blind_rows if row["family"] in {
                                    "skill_labels", "scoring_contracts"}))
            contract_audits = [row for row in blind_rows
                               if row["family"] == "scoring_contracts"]
            self.assertTrue(all(row["context"]["item"].get("prompt")
                                and row["context"]["primary_mapping"].get("item_id")
                                == row["proposal"]["item_id"] for row in contract_audits))

    def test_contract_exclusion_is_explicit_and_cannot_bypass_coverage(self):
        class ExcludeOneContract(FixtureInference):
            def infer(self, task, payload, *, role):
                item_id = str(payload.get("item", {}).get("id", ""))
                if task == "scoring-contract-review" and item_id.endswith(":1"):
                    return {"decision": "reject", "corrected_contract": None,
                            "confidence": 1.0, "rationale": "ambiguous contract",
                            "critical_error": True}
                if task == "scoring-contract-adjudication" and item_id.endswith(":1"):
                    return {"decision": "exclude", "contract": None, "confidence": 1.0,
                            "rationale": "evidence cannot support safe scoring",
                            "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "excluded-contract"), root / "draft", FixtureInference())
            SkillLabelReviewer().review(draft.path, root / "labelled", FixtureInference())
            report = ScoringContractQualifier().qualify(
                root / "labelled", root / "prepared", ExcludeOneContract())
            exclusions = [json.loads(line) for line in
                          (root / "prepared/contracts/scoring-contracts-v1/exclusions.jsonl")
                          .read_text().splitlines()]

        self.assertFalse(report["qualified"])
        self.assertEqual(report["excluded_items"], 1)
        self.assertEqual(exclusions[0]["qualification_status"], "excluded")
        self.assertFalse(report["coverage"]["skill_minimum_ready"])

    def test_preparation_cli_commands_use_documented_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "preparation-cli"), root / "draft", FixtureInference())
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(forge_main(["review-labels", str(draft.path), "--output",
                                            str(root / "labelled"), "--fixture"]), 0)
                self.assertEqual(forge_main(["qualify-contracts", str(root / "labelled"),
                                            "--output", str(root / "prepared"), "--fixture"]), 0)
                self.assertEqual(forge_main(["validate", str(root / "prepared")]), 0)
                self.assertEqual(forge_main(["review-labels", str(draft.path), "--output",
                                            str(root / "labelled"), "--fixture"]), 2)

    def test_forge_launcher_does_not_write_python_cache_into_plugin_source(self):
        launcher = Path("plugins/adaptive-learning-forge/scripts/adaptive-forge").read_text(
            encoding="utf-8")
        self.assertIn("export PYTHONDONTWRITEBYTECODE=1", launcher)

    @staticmethod
    def fixture_spec(root: Path, project_id: str = "production-course"):
        material = root / "lesson.md"
        material.write_text("# Lesson\nObjective: Explain the tested concept.\n", encoding="utf-8")
        license_snapshot = root / "license.html"
        license_snapshot.write_text("Creative Commons Attribution 4.0", encoding="utf-8")
        return ProjectSpec.from_dict({
            "schema_version": "adaptive-project:v1", "project_id": project_id,
            "title": "Production Course", "subject": "testing", "language": "en",
            "audience": "learners", "sources": [{"path": str(material), "license": "CC-BY-4.0",
            "license_evidence": "https://creativecommons.org/licenses/by/4.0/",
            "license_evidence_snapshot": str(license_snapshot)}],
        })

    def prepare_v3(self, draft, root: Path) -> Path:
        labelled = root / f"{draft.path.name}-labelled"
        prepared = root / f"{draft.path.name}-prepared"
        SkillLabelReviewer().review(draft.path, labelled, FixtureInference())
        ScoringContractQualifier().qualify(labelled, prepared, FixtureInference())
        return prepared

    def test_carpentries_objective_directive_is_parsed_deterministically(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lesson.md"
            path.write_text("# Shell\n:::: objectives\n- Explain the shell.\n- Compare CLI and GUI.\n::::\n", encoding="utf-8")
            parsed = SourceParser().parse(path)
        self.assertEqual(parsed.objectives, ("Explain the shell.", "Compare CLI and GUI."))
        self.assertTrue(all(row["locator"].startswith("lines:") for row in parsed.evidence_blocks))

    def test_html_evidence_uses_resolvable_xpath_locators(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lesson.html"
            path.write_text("<html><body><h1>Cells</h1><p>Objective: Explain cells.</p></body></html>",
                            encoding="utf-8")
            parsed = SourceParser().parse(path)
        self.assertEqual(parsed.title, "Cells")
        self.assertTrue(all(row["locator"].startswith("xpath:") for row in parsed.evidence_blocks))

    def test_epub_spine_is_parsed_with_member_and_xpath_locators(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "course.epub"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("META-INF/container.xml", '''<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/content.opf"/></rootfiles></container>''')
                archive.writestr("OPS/content.opf", '''<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="lesson" href="lesson.xhtml"/></manifest><spine><itemref idref="lesson"/></spine></package>''')
                archive.writestr("OPS/lesson.xhtml", '''<html><body><h1>Cells</h1><p>Objective: Explain cell membranes.</p></body></html>''')
            parsed = SourceParser().parse(path)
        self.assertEqual(parsed.title, "Cells")
        self.assertEqual(parsed.objectives, ("Explain cell membranes.",))
        self.assertTrue(all(row["locator"].startswith("epub:OPS/lesson.xhtml#xpath:")
                            for row in parsed.evidence_blocks))

    def test_document_archives_reject_unsafe_member_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unsafe.docx"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("../outside.xml", "<x/>")
                archive.writestr("word/document.xml", "<document><p>Learning text</p></document>")
            with self.assertRaisesRegex(ValueError, "unsafe member path"):
                SourceParser().parse(path)

    def test_remote_download_policy_rejects_plain_http_and_private_networks(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            validate_public_https_url("http://example.com/course.md")
        with self.assertRaisesRegex(ValueError, "non-public"):
            validate_public_https_url("https://127.0.0.1/course.md")

    def test_production_packaging_rejects_a_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(self.fixture_spec(root), root / "draft", FixtureInference())
            with self.assertRaisesRegex(ValueError, "adaptive-serving-release:v3"):
                PluginPackager().package(draft.path, root / "packages")

    def test_fixture_inference_cannot_claim_or_package_a_production_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = self.fixture_spec(root, "fixture-bypass")
            with self.assertRaisesRegex(ValueError, "development-only"):
                ProductionPipeline().run(spec, root / "workspace", FixtureInference(),
                                         package_output=root / "packages")
            draft = AdaptiveCourseCompiler().compile(spec, root / "draft", FixtureInference())
            QualificationRunner().qualify(draft.path, root / "qualified", FixtureInference())
            SkillLabelReviewer().review(root / "qualified", root / "qualified-labelled",
                                        FixtureInference())
            ScoringContractQualifier().qualify(root / "qualified-labelled", root / "prepared",
                                                FixtureInference())
            with self.assertRaisesRegex(ValueError, "Codex model-qualified"):
                PluginPackager().package(root / "prepared", root / "packages")

    def test_qualification_includes_all_required_families(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(self.fixture_spec(root), root / "draft", FixtureInference())
            report = QualificationRunner().qualify(draft.path, root / "qualified", FixtureInference())
        self.assertFalse(report["qualified"])
        self.assertTrue(report["audit_passed"])
        self.assertFalse(report["production_inference"])
        self.assertEqual({row["family"] for row in report["families"]},
                         {"skills", "mappings", "scoring_items", "prerequisites"})
        self.assertEqual(next(row for row in report["families"] if row["family"] == "prerequisites")["population_size"], 0)

    def test_failed_skill_audit_can_be_remediated_with_lineage(self):
        class RejectSkillAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit" and payload["family"] == "skills":
                    return {"decision": "reject", "confidence": .99, "rationale": "wording repair", "critical_error": True, "replacement": None}
                return super().infer(task, payload, role=role)

        class RepairSkill(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "skill-remediation" and role == "worker":
                    return {"statement": "Explain the tested concept accurately.", "action": "Explain",
                            "object": "the tested concept", "conditions": ["accurately"],
                            "representations": [], "confidence": 1.0}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(self.fixture_spec(root), root / "draft", FixtureInference())
            report = QualificationRunner().qualify(draft.path, root / "failed", RejectSkillAudit())
            self.assertFalse(report["qualified"])
            remediation = RemediationRunner().remediate(root / "failed", root / "remediated", RepairSkill(), round_number=1)
            skills = [json.loads(line) for line in (root / "remediated/graph/skills.jsonl").read_text().splitlines()]
        self.assertGreaterEqual(remediation["changed"], 1)
        self.assertIn("supersedes", skills[0])

    def test_failed_compound_mapping_regenerates_an_atomic_item_and_scoring_contract(self):
        class RejectMappingAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit" and payload["family"] == "mappings":
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "item is compound for its primary mapping",
                            "critical_error": True,
                            "replacement": "Ask only about the mapped capability."}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "mapping-repair"), root / "draft", FixtureInference())
            QualificationRunner().qualify(draft.path, root / "failed", RejectMappingAudit())
            remediation = RemediationRunner().remediate(
                root / "failed", root / "remediated", FixtureInference(), round_number=1)
            validation = ReleaseValidator().validate(root / "remediated")
            repaired = [json.loads(line) for line in
                        (root / "remediated/audit/remediation_round_1.jsonl").read_text().splitlines()]

        self.assertTrue(validation["valid"], validation)
        self.assertEqual(remediation["unresolved"], 0)
        self.assertTrue(all(row.get("item_revised") for row in repaired if row["family"] == "mappings"))

    def test_remediation_replenishes_practice_after_skill_revision_and_remap(self):
        class RejectSkillAndMapping(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit":
                    proposal = payload["proposal"]
                    if payload["family"] == "skills" and "alpha" in proposal.get("statement", "").lower():
                        return {"decision": "reject", "confidence": .99,
                                "rationale": "revise alpha wording", "critical_error": True,
                                "replacement": "Explain alpha precisely."}
                    if (payload["family"] == "mappings"
                            and "alpha" in proposal.get("skill_statement", "").lower()
                            and "check 1" in proposal.get("prompt", "")):
                        return {"decision": "reject", "confidence": .99,
                                "rationale": "the first alpha item measures beta", "critical_error": True,
                                "replacement": None}
                return super().infer(task, payload, role=role)

        class RepairAndRemap(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "skill-remediation":
                    return {"statement": "Explain alpha precisely.", "action": "Explain",
                            "object": "alpha", "conditions": ["precisely"],
                            "representations": [], "confidence": 1.0}
                if task == "mapping-remediation":
                    return {"skill_id": payload["candidate_skill_ids"][-1], "confidence": 1.0}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "two-skills.md"
            material.write_text(
                "# Two skills\nObjective: Explain alpha behavior.\n"
                "Objective: Explain beta behavior.\n", encoding="utf-8")
            license_snapshot = root / "license.html"
            license_snapshot.write_text("CC BY 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "coverage-repair", "title": "Coverage Repair",
                "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(license_snapshot),
                "license_evidence_snapshot": str(license_snapshot)}]})
            draft = AdaptiveCourseCompiler().compile(spec, root / "draft", FixtureInference())
            QualificationRunner().qualify(draft.path, root / "failed", RejectSkillAndMapping())
            remediation = RemediationRunner().remediate(
                root / "failed", root / "remediated", RepairAndRemap(), round_number=1)
            validation = ReleaseValidator().validate(root / "remediated")
            qrows = [json.loads(line) for line in
                     (root / "remediated/qmatrix/primary_q_matrix.jsonl").read_text().splitlines()]
            resolutions = [json.loads(line) for line in
                           (root / "remediated/audit/remediation_round_1.jsonl").read_text().splitlines()]

        counts = {}
        for row in qrows:
            counts[row["skill_id"]] = counts.get(row["skill_id"], 0) + 1
        self.assertTrue(validation["valid"], validation)
        self.assertTrue(all(value >= 2 for value in counts.values()))
        self.assertIn("coverage_item_added", {row["outcome"] for row in resolutions})
        self.assertEqual(remediation["unresolved"], 0)

    def test_failed_scoring_remediation_quarantines_and_replaces_the_item(self):
        class RejectOneScoringAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if (task == "qualification-audit" and payload["family"] == "scoring_items"
                        and "check 1" in payload["proposal"].get("prompt", "")):
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "ambiguous scoring", "critical_error": True,
                            "replacement": None}
                return super().infer(task, payload, role=role)

        class RejectRepairButAcceptReplacement(FixtureInference):
            def infer(self, task, payload, *, role):
                if task in {"item-review", "item-adjudication"} and payload.get("qualification_feedback"):
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "repair remains ambiguous", "critical_error": True,
                            "replacement": None}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "replace-scoring"), root / "draft", FixtureInference())
            original_items = {json.loads(line)["item_id"] for line in
                              (draft.path / "qmatrix/primary_q_matrix.jsonl").read_text().splitlines()}
            QualificationRunner().qualify(draft.path, root / "failed", RejectOneScoringAudit())
            RemediationRunner().remediate(root / "failed", root / "remediated",
                                          RejectRepairButAcceptReplacement(), round_number=1)
            validation = ReleaseValidator().validate(root / "remediated")
            replacement_items = {json.loads(line)["item_id"] for line in
                                  (root / "remediated/qmatrix/primary_q_matrix.jsonl").read_text().splitlines()}
            resolutions = [json.loads(line) for line in
                           (root / "remediated/audit/remediation_round_1.jsonl").read_text().splitlines()]

        self.assertTrue(validation["valid"], validation)
        self.assertNotEqual(original_items, replacement_items)
        self.assertIn("excluded_for_regeneration", {row["outcome"] for row in resolutions})
        self.assertIn("coverage_item_added", {row["outcome"] for row in resolutions})

    def test_fixture_production_pipeline_reaches_packaged_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = ProductionPipeline().run(self.fixture_spec(root), root / "workspace", FixtureInference(),
                                                package_output=root / "packages",
                                                allow_development_inference=True)
            plugin = Path(report["plugin"])
            self.assertFalse(report["qualified"])
            self.assertTrue(report["development_simulation"])
            self.assertTrue(report["development_audit_passed"])
            self.assertEqual(report["validation"]["errors"], [])
            self.assertEqual(plugin.name, "production-course-adaptive-tutor")
            self.assertTrue((plugin / "THIRD_PARTY.md").is_file())
            self.assertTrue((plugin / "wheelhouse" / "requirements.lock").is_file())
            bootstrap = (plugin / "scripts" / "bootstrap-runtime").read_text(encoding="utf-8")
            self.assertIn('--requirement "$ROOT/wheelhouse/requirements.lock"', bootstrap)
            self.assertIn("--no-index", bootstrap)
            self.assertIn("runtime-cp311-$LOCK_ID", bootstrap)
            self.assertIn("1>&2", bootstrap)
            self.assertIn("bootstrap-lock", bootstrap)

    def test_pipeline_retries_excluded_contract_through_shared_remediation_budget(self):
        class AcceptContractAfterFeedback(FixtureInference):
            def __init__(self):
                super().__init__()
                self.contract_attempts = {}

            def infer(self, task, payload, *, role):
                item_id = str(payload.get("item", {}).get("id", ""))
                if task == "scoring-contract":
                    self.contract_attempts[item_id] = self.contract_attempts.get(item_id, 0) + 1
                if (task == "scoring-contract-review" and item_id.endswith(":1")
                        and self.contract_attempts.get(item_id) == 1):
                    return {"decision": "reject", "corrected_contract": None,
                            "confidence": 1.0, "rationale": "regenerate with feedback",
                            "critical_error": True}
                if (task == "scoring-contract-adjudication" and item_id.endswith(":1")
                        and self.contract_attempts.get(item_id) == 1):
                    return {"decision": "exclude", "contract": None, "confidence": 1.0,
                            "rationale": "first contract remains ambiguous",
                            "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = ProductionPipeline().run(
                self.fixture_spec(root, "contract-retry"), root / "workspace",
                AcceptContractAfterFeedback(), package_output=root / "packages",
                allow_development_inference=True)

        self.assertTrue(report["development_audit_passed"])
        self.assertEqual(len(report["rounds"]), 2)
        self.assertEqual(report["rounds"][0]["remediation"]["unresolved"], 0)
        self.assertTrue(report["validation"]["valid"])

    def test_production_pipeline_resumes_only_hash_matching_stages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = self.fixture_spec(root, "resume-course")
            pipeline = ProductionPipeline()
            first = pipeline.run(spec, root / "workspace", FixtureInference(),
                                 package_output=root / "packages", allow_development_inference=True)
            second = pipeline.run(spec, root / "workspace", FixtureInference(),
                                  package_output=root / "packages", allow_development_inference=True)
            self.assertEqual(first["plugin"], second["plugin"])

            Path(spec.sources[0]["path"]).write_text(
                "# Changed\nObjective: Explain a different concept.\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "(inputs|source inventory) changed"):
                pipeline.run(spec, root / "workspace", FixtureInference(),
                             package_output=root / "packages", allow_development_inference=True)

    def test_unresolved_remediation_returns_auditable_residual_instead_of_packaging(self):
        class UnrepairableSkill(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit" and payload["family"] == "skills":
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "unsupported skill", "critical_error": True,
                            "replacement": None}
                if task in {"skill-review", "skill-adjudication"} and payload.get("qualification_feedback"):
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "evidence remains insufficient",
                            "critical_error": True, "replacement": None}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = ProductionPipeline().run(
                self.fixture_spec(root, "unrepairable-course"), root / "workspace",
                UnrepairableSkill(), package_output=root / "packages",
                allow_development_inference=True,
            )

            self.assertFalse(report["qualified"])
            self.assertFalse(report["validation"]["valid"])
            self.assertTrue((root / "workspace/residual_review.json").is_file())
            self.assertFalse((root / "packages").exists())

    def test_unfillable_draft_coverage_returns_residual_instead_of_raising(self):
        class RejectAllItems(FixtureInference):
            def infer(self, task, payload, *, role):
                if task in {"item-review", "item-adjudication"}:
                    return {"decision": "reject", "confidence": .99,
                            "rationale": "no evidence-faithful item available",
                            "critical_error": True, "replacement": None}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = ProductionPipeline().run(
                self.fixture_spec(root, "unfillable-course"), root / "workspace",
                RejectAllItems(), package_output=root / "packages",
                allow_development_inference=True)

            self.assertFalse(report["qualified"])
            self.assertEqual(report["stage"], "draft-validation")
            self.assertIn("insufficient_practice_items",
                          {row["code"] for row in report["validation"]["errors"]})
            self.assertTrue((root / "workspace/residual_review.json").is_file())
            self.assertFalse((root / "packages").exists())

    def test_pipeline_uses_its_remediation_budget_to_close_draft_item_coverage(self):
        class RecoverCoverage(FixtureInference):
            coverage_round = False

            def infer(self, task, payload, *, role):
                if task == "item" and payload.get("remediation_round"):
                    self.coverage_round = True
                if (task in {"item-review", "item-adjudication"} and not self.coverage_round
                        and "check 1" not in payload.get("item", {}).get("prompt", "")):
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "exercise needs the coverage repair pass",
                            "replacement": None, "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = ProductionPipeline().run(
                self.fixture_spec(root, "coverage-stage"), root / "workspace",
                RecoverCoverage(), package_output=root / "packages",
                allow_development_inference=True)

        self.assertTrue(report["development_audit_passed"])
        self.assertIsNotNone(report["prequalification_remediation"])
        self.assertEqual(report["prequalification_remediation"]["unresolved"], 0)
        self.assertTrue(report["validation"]["valid"])

    def test_rejected_generated_item_is_retried_before_failing_coverage(self):
        class RejectFirstGeneratedItem(FixtureInference):
            rejected = False

            def infer(self, task, payload, *, role):
                if task == "item-review" and role == "judge" and not self.rejected:
                    self.rejected = True
                    self.calls.append({"task": task, "role": role, "payload": dict(payload)})
                    return {"decision": "reject", "confidence": 1.0, "rationale": "exercise repair path"}
                if task == "item-adjudication" and role == "adjudicator" and payload["judgment"]["rationale"] == "exercise repair path":
                    self.calls.append({"task": task, "role": role, "payload": dict(payload)})
                    return {"decision": "reject", "confidence": 1.0, "rationale": "generate another item"}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "lesson.md"
            material.write_text("# Lesson\nObjective: Explain the tested concept.\n", encoding="utf-8")
            spec = ProjectSpec.from_dict({
                "schema_version": "adaptive-project:v1", "project_id": "retry-items",
                "title": "Retry Items", "subject": "testing", "language": "en",
                "audience": "learners", "sources": [{"path": str(material),
                "license": "CC-BY-4.0", "license_evidence": "https://creativecommons.org/licenses/by/4.0/"}],
            })
            release = AdaptiveCourseCompiler().compile(spec, root / "build", RejectFirstGeneratedItem())
            report = ReleaseValidator().validate(release.path)

        self.assertTrue(report["valid"], report)
        self.assertEqual(release.metrics["items"], 2)

    def test_rejected_mapping_supersedes_its_orphan_scoring_review(self):
        class RejectFirstMapping(FixtureInference):
            rejected = False

            def infer(self, task, payload, *, role):
                if task == "mapping-review" and role == "judge" and not self.rejected:
                    self.rejected = True
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "item does not assess the selected skill",
                            "critical_error": True, "replacement": None}
                if (task == "mapping-adjudication" and role == "adjudicator"
                        and payload["judgment"]["rationale"] == "item does not assess the selected skill"):
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "repair the item before mapping",
                            "critical_error": True, "replacement": None}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "orphan-review"), root / "release", RejectFirstMapping())
            qrows = [json.loads(line) for line in
                     (release.path / "qmatrix/primary_q_matrix.jsonl").read_text().splitlines()]
            reviews = [json.loads(line) for line in
                       (release.path / "audit/model_reviews.jsonl").read_text().splitlines()]

        active_scoring = [row for row in reviews
                          if row["assertion_type"] == "scoring_item" and row.get("active", True)]
        self.assertEqual(len(active_scoring), len(qrows))
        self.assertTrue(any(row.get("superseded") for row in reviews
                            if row["assertion_type"] == "scoring_item"))

    def test_source_item_scoring_retries_until_the_explicit_answer_is_preserved(self):
        class OmitAnswerOnce(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "scoring" and payload.get("generation_attempt") == 1:
                    return {"acceptable_answers": ["5"],
                            "worked_solution": "An intentionally wrong first proposal.",
                            "rubric": [{"criterion": "Answers", "points": 1}],
                            "scorer_type": "exact_text", "confidence": 1.0}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "arithmetic.md"
            material.write_text(
                "# Arithmetic\nObjective: Calculate two plus two.\n"
                "Question: What is 2 + 2?\nAnswer: 4\n", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("Creative Commons Attribution 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "source-scoring", "title": "Source Scoring",
                "subject": "arithmetic", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(snapshot),
                "license_evidence_snapshot": str(snapshot)}]})
            inference = OmitAnswerOnce()
            release = AdaptiveCourseCompiler().compile(spec, root / "release", inference)
            validation = ReleaseValidator().validate(release.path)
            source_item_id = "item:source-scoring:1:1"
            scoring = [json.loads(line) for line in
                       (release.path / "psychometrics/scoring_specs.jsonl").read_text().splitlines()]
            reviews = [json.loads(line) for line in
                       (release.path / "audit/model_reviews.jsonl").read_text().splitlines()]

        source_spec = next(row for row in scoring if row["item_id"] == source_item_id)
        source_reviews = [row for row in reviews if row["assertion_type"] == "scoring_item"
                          and row.get("proposal", {}).get("item_id") == source_item_id]
        self.assertTrue(validation["valid"], validation)
        self.assertIn("4", source_spec["acceptable_answers"])
        self.assertGreaterEqual(len(source_reviews), 2)
        self.assertFalse(source_reviews[0]["active"])
        self.assertTrue(source_reviews[0]["superseded"])

    def test_semantic_skill_merge_requires_sol_high_adjudication(self):
        class MergeSynonyms(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "dedupe":
                    return {"decision": "merge",
                            "canonical_skill_id": payload["candidate_skill_ids"][0],
                            "rationale": "same mastery interpretation", "confidence": 1.0}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "synonyms.md"
            material.write_text(
                "# Synonyms\nObjective: Explain alpha behavior.\n"
                "Objective: Describe how alpha behaves.\n", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("CC BY 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "semantic-merge", "title": "Semantic Merge",
                "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(snapshot),
                "license_evidence_snapshot": str(snapshot)}]})
            inference = MergeSynonyms()
            release = AdaptiveCourseCompiler().compile(spec, root / "release", inference)
            validation = ReleaseValidator().validate(release.path)
            decisions = [json.loads(line) for line in
                         (release.path / "audit/dedupe_decisions.jsonl").read_text().splitlines()]

        self.assertTrue(validation["valid"], validation)
        self.assertEqual(release.metrics["skills"], 1)
        self.assertEqual(decisions[0]["decision"], "merge")
        self.assertTrue(any(call["task"] == "dedupe-adjudication"
                            and call["role"] == "adjudicator" for call in inference.calls))

    def test_rejected_sol_high_skill_merge_remains_an_invalid_residual(self):
        class RejectMerge(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "dedupe":
                    return {"decision": "merge",
                            "canonical_skill_id": payload["candidate_skill_ids"][0],
                            "rationale": "possible duplicate", "confidence": 1.0}
                if task == "dedupe-adjudication":
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "scope is not demonstrably equivalent",
                            "replacement": None, "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "ambiguous.md"
            material.write_text(
                "# Ambiguous\nObjective: Explain alpha behavior.\n"
                "Objective: Describe how alpha behaves.\n", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("CC BY 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "merge-residual", "title": "Merge Residual",
                "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(snapshot),
                "license_evidence_snapshot": str(snapshot)}]})
            release = AdaptiveCourseCompiler().compile(spec, root / "release", RejectMerge())
            validation = ReleaseValidator().validate(release.path)

        self.assertFalse(validation["valid"])
        self.assertIn("unresolved_skill_deduplication",
                      {row["code"] for row in validation["errors"]})

    def test_low_confidence_sol_high_acceptance_does_not_qualify(self):
        class LowConfidenceAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit" and payload["family"] == "skills":
                    return {"decision": "accept", "confidence": .89,
                            "rationale": "not confident enough", "replacement": None,
                            "critical_error": False}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "low-confidence"), root / "draft", FixtureInference())
            report = QualificationRunner().qualify(
                draft.path, root / "qualified", LowConfidenceAudit())
            audits = [json.loads(line) for line in
                      (root / "qualified/audit/sol_high_qualification.jsonl").read_text().splitlines()]

        skills = next(row for row in report["families"] if row["family"] == "skills")
        self.assertFalse(report["audit_passed"])
        self.assertFalse(skills["qualified"])
        self.assertEqual(skills["authoritative_rejections"], 1)
        self.assertIn("duplicate_candidates", next(row for row in audits
                      if row["family"] == "skills")["context"])

    def test_scoring_repair_cannot_keep_an_item_when_its_mapping_is_rejected(self):
        class RejectOneScoringAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if (task == "qualification-audit" and payload["family"] == "scoring_items"
                        and "check 1" in payload["proposal"].get("prompt", "")):
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "repair scoring", "replacement": None,
                            "critical_error": True}
                return super().infer(task, payload, role=role)

        class RejectRepairedMapping(FixtureInference):
            def infer(self, task, payload, *, role):
                if (task in {"mapping-review", "mapping-adjudication"}
                        and payload.get("qualification_feedback")):
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "revised prompt no longer measures the skill",
                            "replacement": None, "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "mapping-after-scoring"), root / "draft", FixtureInference())
            original = {json.loads(line)["item_id"] for line in
                        (draft.path / "qmatrix/primary_q_matrix.jsonl").read_text().splitlines()}
            QualificationRunner().qualify(draft.path, root / "failed", RejectOneScoringAudit())
            RemediationRunner().remediate(root / "failed", root / "remediated",
                                          RejectRepairedMapping(), round_number=1)
            validation = ReleaseValidator().validate(root / "remediated")
            final = {json.loads(line)["item_id"] for line in
                     (root / "remediated/qmatrix/primary_q_matrix.jsonl").read_text().splitlines()}
            reviews = [json.loads(line) for line in
                       (root / "remediated/audit/model_reviews.jsonl").read_text().splitlines()]

        rejected_repairs = [row for row in reviews if row["assertion_type"] == "mapping"
                            and row.get("remediation_round") == 1
                            and row["judgment"]["decision"] == "reject"]
        self.assertTrue(validation["valid"], validation)
        self.assertNotEqual(original, final)
        self.assertTrue(rejected_repairs)
        self.assertTrue(all(not row.get("active", True) for row in rejected_repairs))

    def test_prerequisite_remediation_rejects_an_endpoint_outside_the_review_pair(self):
        class RejectPrerequisiteAudit(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "qualification-audit" and payload["family"] == "prerequisites":
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "re-evaluate relation", "replacement": None,
                            "critical_error": True}
                return super().infer(task, payload, role=role)

        class InjectEndpoint(FixtureInference):
            def infer(self, task, payload, *, role):
                if task == "prerequisite-remediation":
                    return {"classification": "hard",
                            "dependent_skill_id": payload["left"]["id"],
                            "prerequisite_skill_id": "skill:not-in-review-pair",
                            "evidence_ids": [row["id"] for row in payload["evidence_records"][:1]],
                            "rationale": "malicious endpoint", "confidence": 1.0}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "two.md"
            material.write_text("# Two\nObjective: Explain alpha behavior.\n"
                                "Objective: Explain beta behavior.\n", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("CC BY 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "endpoint-containment", "title": "Endpoint Containment",
                "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(snapshot),
                "license_evidence_snapshot": str(snapshot)}]})
            draft = AdaptiveCourseCompiler().compile(spec, root / "draft", FixtureInference())
            QualificationRunner().qualify(draft.path, root / "failed", RejectPrerequisiteAudit())
            result = RemediationRunner().remediate(root / "failed", root / "remediated",
                                                   InjectEndpoint(), round_number=1)
            groups = [json.loads(line) for line in
                      (root / "remediated/prerequisites/requirement_groups.jsonl").read_text().splitlines()]

        self.assertEqual(groups, [])
        self.assertGreater(result["unresolved"], 0)

    def test_validator_fails_closed_instead_of_raising_on_malformed_field_types(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "malformed-release"), root / "release", FixtureInference())
            nodes_path = release.path / "graph/nodes.jsonl"
            nodes = [json.loads(line) for line in nodes_path.read_text().splitlines()]
            nodes[0]["evidence_ids"] = None
            nodes_path.write_text("".join(json.dumps(row) + "\n" for row in nodes), encoding="utf-8")
            _write_checksums(release.path)
            report = ReleaseValidator().validate(release.path)

        self.assertFalse(report["valid"])
        self.assertTrue({row["code"] for row in report["errors"]}
                        & {"schema_validation_error", "malformed_release_structure"})

    def test_project_spec_uses_the_approved_model_authorities(self):
        spec = ProjectSpec.from_dict({
            "schema_version": "adaptive-project:v1",
            "project_id": "intro-biology",
            "title": "Intro Biology",
            "subject": "biology",
            "language": "en",
            "audience": "secondary learners",
            "sources": [{"path": "biology.md", "license": "CC-BY-4.0"}],
        })

        self.assertEqual(spec.model_roles["worker"], {"model": "luna", "effort": "medium"})
        self.assertEqual(spec.model_roles["judge"], {"model": "sol", "effort": "low"})
        self.assertEqual(spec.model_roles["adjudicator"], {"model": "sol", "effort": "high"})
        self.assertEqual(spec.release_policy, "model-qualified-low-stakes")

    def test_project_metadata_rejects_manifest_or_skill_injection(self):
        with self.assertRaisesRegex(ValueError, "single printable line"):
            ProjectSpec.from_dict({
                "schema_version": "adaptive-project:v1", "project_id": "unsafe",
                "title": "Course\n---\nmalicious: true", "subject": "testing",
                "audience": "learners", "sources": [{"path": "course.md"}],
            })

    def test_codex_cache_identity_covers_policy_model_effort_and_schema(self):
        identity = CodexInference("unused").cache_identity("mapping-review", "judge")
        self.assertEqual(identity["policy_version"], "adaptive-codex-inference:v6")
        self.assertEqual(identity["model"], "gpt-5.6-sol")
        self.assertEqual(identity["reasoning_effort"], "low")
        self.assertEqual(identity["output_schema"]["required"],
                         ["decision", "confidence", "rationale", "replacement", "critical_error"])

    def test_codex_worker_schemas_use_the_supported_structured_output_subset(self):
        def keywords(value):
            if isinstance(value, dict):
                return set(value) | set().union(*(keywords(child) for child in value.values()), set())
            if isinstance(value, list):
                return set().union(*(keywords(child) for child in value), set())
            return set()

        inference = CodexInference("unused")
        for task in {"objective", "skill", "dedupe", "mapping", "item", "scoring",
                     "prerequisite", "skill-remediation", "mapping-remediation",
                     "item-remediation", "prerequisite-remediation"}:
            self.assertNotIn("uniqueItems", keywords(inference._schema(task, "worker")), task)
        contract = inference._schema("scoring-contract", "worker")
        self.assertEqual(contract["properties"]["schema_version"]["type"], "string")
        self.assertEqual(contract["properties"]["parameter_status"]["type"], "string")

    def test_inventory_fails_closed_without_documented_license(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "course.md"
            source.write_text("# Course\n\nLearning content.", encoding="utf-8")
            inventory = SourceInventory().inspect([{"path": str(source)}])

        self.assertFalse(inventory.release_allowed)
        self.assertEqual(inventory.records[0]["status"], "blocked_license")
        self.assertEqual(len(inventory.records[0]["sha256"]), 64)

    def test_inventory_uses_downloaded_path_when_source_also_retains_url(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "course.md"
            source.write_text("# Course", encoding="utf-8")
            inventory = SourceInventory().inspect([{
                "path": str(source), "url": "https://example.test/course.md",
                "license": "CC-BY-4.0", "license_evidence": "https://example.test/license",
            }])
        self.assertTrue(inventory.release_allowed)
        self.assertFalse(inventory.production_release_allowed)
        self.assertEqual(inventory.records[0]["status"], "ready")

    def test_production_inventory_rejects_a_mismatched_license_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "course.md"
            source.write_text("# Course", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("This page contains no reuse permission.", encoding="utf-8")
            inventory = SourceInventory().inspect([{
                "path": str(source), "license": "CC-BY-4.0",
                "license_evidence": "https://example.test/license",
                "license_evidence_snapshot": str(snapshot),
            }])
        self.assertFalse(inventory.release_allowed)
        self.assertFalse(inventory.production_release_allowed)
        self.assertEqual(inventory.records[0]["status"], "blocked_license_evidence_mismatch")

    def test_requirement_group_supports_any_of_without_weakening_hard_edges(self):
        group = RequirementGroup.from_dict({
            "id": "requirement-group:analysis:1",
            "dependent_skill_id": "skill:analysis",
            "mode": "any_of",
            "member_skill_ids": ["skill:algebra", "skill:geometry"],
            "strength": "hard",
            "evidence_ids": ["evidence:1"],
            "review_status": "accepted",
        })

        self.assertFalse(group.satisfied_by({"skill:arithmetic"}))
        self.assertTrue(group.satisfied_by({"skill:geometry"}))

    def test_sol_high_audit_is_required_for_model_qualification(self):
        policy = QualificationPolicy()
        accepted = [
            {"id": f"skill:{index}", "critical_error": False, "agrees": True}
            for index in range(200)
        ]
        report = policy.evaluate_family("skills", accepted, population_size=1000)
        self.assertTrue(report["qualified"])
        self.assertEqual(report["review_authority"], "sol:high")

        accepted[0]["critical_error"] = True
        rejected = policy.evaluate_family("skills", accepted, population_size=1000)
        self.assertFalse(rejected["qualified"])

        accepted[0]["critical_error"] = False
        accepted[0]["agrees"] = False
        known_rejection = policy.evaluate_family("skills", accepted, population_size=1000)
        self.assertFalse(known_rejection["qualified"])
        self.assertEqual(known_rejection["authoritative_rejections"], 1)

    def test_qualification_sample_combines_risk_and_baseline_strata(self):
        rows = [
            {"proposal": {"statement": f"Compare alpha and beta {index}"},
             "evidence_ids": ["evidence:1"], "kind": "risk"}
            for index in range(100)
        ] + [
            {"proposal": {"statement": f"Explain concept {index}"},
             "evidence_ids": ["evidence:1"], "kind": "baseline"}
            for index in range(200)
        ]
        sample = QualificationPolicy().sample(rows, "skills")
        self.assertEqual(len(sample), 200)
        self.assertEqual(sum(row["kind"] == "risk" for row in sample), 100)
        self.assertEqual(sum(row["kind"] == "baseline" for row in sample), 100)

    def test_rejected_skill_is_repaired_before_objective_can_enter_serving(self):
        class RejectFirstSkill(FixtureInference):
            rejected = False

            def infer(self, task, payload, *, role):
                if task == "skill-review" and not self.rejected:
                    self.rejected = True
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "first proposal is not measurable",
                            "replacement": None, "critical_error": True}
                if (task == "skill-adjudication"
                        and payload.get("judgment", {}).get("rationale") == "first proposal is not measurable"):
                    return {"decision": "reject", "confidence": 1.0,
                            "rationale": "repair required", "replacement": None,
                            "critical_error": True}
                return super().infer(task, payload, role=role)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inference = RejectFirstSkill()
            release = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "skill-retry"), root / "release", inference)
            validation = ReleaseValidator().validate(release.path)
            reviews = [json.loads(line) for line in
                       (release.path / "audit/model_reviews.jsonl").read_text().splitlines()]
        self.assertTrue(validation["valid"], validation)
        self.assertTrue(any(call["task"] == "skill-remediation" for call in inference.calls))
        self.assertEqual(sum(row["assertion_type"] == "skill" and row.get("active", True)
                             for row in reviews), 1)

    def test_qualification_finds_nested_evidence_ids(self):
        from adaptive_forge.evidence import nested_evidence_ids
        self.assertEqual(
            nested_evidence_ids({"proposal": {"evidence_ids": ["evidence:1"]}}),
            {"evidence:1"},
        )

    def test_compiler_builds_a_serving_release_from_explicit_learning_material(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "biology.md"
            material.write_text(
                "# Cell Biology\n\n## Cell membrane\n"
                "Objective: Explain how the cell membrane regulates transport.\n\n"
                "Question: What is the role of the cell membrane?\n"
                "Answer: It controls movement of substances into and out of the cell.\n",
                encoding="utf-8",
            )
            spec = ProjectSpec.from_dict({
                "schema_version": "adaptive-project:v1", "project_id": "cell-biology",
                "title": "Cell Biology", "subject": "biology", "language": "en",
                "audience": "secondary learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                             "license_evidence": "https://creativecommons.org/licenses/by/4.0/"}],
            })
            inference = FixtureInference()
            release = AdaptiveCourseCompiler().compile(spec, root / "build", inference)

            self.assertEqual(release.status, "draft")
            self.assertEqual(release.metrics["skills"], 1)
            self.assertEqual(release.metrics["items"], 2)
            self.assertTrue((release.path / "graph" / "nodes.jsonl").is_file())
            self.assertTrue((release.path / "qmatrix" / "primary_q_matrix.jsonl").is_file())
            self.assertEqual(inference.calls[0]["role"], "worker")
            self.assertEqual(inference.calls[1]["role"], "judge")
            review_rows = [json.loads(line) for line in (release.path / "audit/model_reviews.jsonl").read_text().splitlines()]
            self.assertIn("mapping", {row["assertion_type"] for row in review_rows})
            self.assertTrue(all(row.get("evidence_ids") for row in review_rows if row["assertion_type"] in {"skill", "mapping"}))

    def test_packager_emits_a_self_contained_plugin_without_raw_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "biology.md"
            material.write_text("# Biology\nObjective: Explain cells.\n", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "cell-biology", "title": "Cell Biology", "subject": "biology",
                "language": "en", "audience": "learners", "sources": [{"path": str(material),
                "license": "CC-BY-4.0", "license_evidence": "https://creativecommons.org/licenses/by/4.0/"}]})
            draft = AdaptiveCourseCompiler().compile(spec, root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)

            self.assertTrue((plugin / ".codex-plugin" / "plugin.json").is_file())
            self.assertTrue((plugin / "skills" / "learn-cell-biology" / "SKILL.md").is_file())
            self.assertTrue((plugin / ".mcp.json").is_file())
            self.assertFalse((plugin / "sources").exists())
            openai_yaml = (plugin / "skills/learn-cell-biology/agents/openai.yaml").read_text()
            self.assertIn('type: "mcp"', openai_yaml)
            self.assertIn('value: "cell-biology"', openai_yaml)
            self.assertTrue((plugin / "skills/learn-cell-biology/references/action-protocol.md").is_file())
            self.assertTrue((plugin / "skills/learn-cell-biology/references/safety-policy.md").is_file())

    def test_generated_plugin_bootstraps_offline_on_a_clean_first_run(self):
        if (platform.system() != "Darwin" or platform.machine() != "arm64"
                or sys.version_info[:2] != (3, 11)):
            self.skipTest("offline bootstrap is supported on macOS arm64 with CPython 3.11")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "bootstrap-clean"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            runtime = root / "runtime"
            env = {**os.environ, "ADAPTIVE_RUNTIME_DIR": str(runtime),
                   "PYTHON": sys.executable}
            first = subprocess.run([str(plugin / "scripts/bootstrap-runtime")], env=env,
                                   text=True, capture_output=True, check=True, timeout=120)
            second = subprocess.run([str(plugin / "scripts/bootstrap-runtime")], env=env,
                                    text=True, capture_output=True, check=True, timeout=30)
            verified = subprocess.run([str(plugin / "scripts/verify-installation")], env=env,
                                      text=True, capture_output=True, check=True, timeout=60)
            verification_report = json.loads(verified.stdout)
        bootstrapped_python = Path(first.stdout.strip())
        self.assertEqual(bootstrapped_python.parent.name, "bin")
        self.assertEqual(bootstrapped_python.parent.parent.parent, runtime)
        self.assertTrue(bootstrapped_python.parent.parent.name.startswith("runtime-cp311-"))
        self.assertNotIn("Processing ", first.stdout)
        self.assertEqual(second.stdout, first.stdout)
        self.assertEqual(second.stderr, "")
        self.assertEqual("passed", verification_report["status"])
        self.assertEqual(8, verification_report["tool_count"])
        self.assertIn(verification_report["terminal_action"],
                      {"skill_cleared", "present_recommendations", "complete"})

    def test_generated_plugin_includes_black_box_stdio_verifier(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "installation-probe"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            verifier = plugin / "scripts" / "verify-installation"
            probe = plugin / "scripts" / "verify_installation.py"
            self.assertTrue(verifier.is_file())
            self.assertTrue(os.access(verifier, os.X_OK))
            self.assertTrue(probe.is_file())
            text = probe.read_text(encoding="utf-8")
            self.assertIn("stdio_client", text)
            self.assertIn("EXPECTED_TOOLS", text)
            self.assertIn("restart did not restore the exact open action", text)

    def test_release_validator_rejects_a_dangling_serving_edge(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "graph").mkdir(parents=True)
            (root / "qmatrix").mkdir(); (root / "psychometrics").mkdir(); (root / "audit").mkdir(); (root / "prerequisites").mkdir()
            (root / "release_manifest.json").write_text(json.dumps({"release_status": "draft"}), encoding="utf-8")
            (root / "graph/nodes.jsonl").write_text(json.dumps({"id": "content:1", "type": "resource"}) + "\n", encoding="utf-8")
            (root / "graph/skills.jsonl").write_text("", encoding="utf-8")
            (root / "graph/evidence.jsonl").write_text("", encoding="utf-8")
            (root / "graph/edges.jsonl").write_text(json.dumps({"id": "edge:1", "relation": "contains", "source": "content:1", "target": "missing", "review_status": "accepted"}) + "\n", encoding="utf-8")
            (root / "qmatrix/primary_q_matrix.jsonl").write_text("", encoding="utf-8")
            (root / "psychometrics/scoring_specs.jsonl").write_text("", encoding="utf-8")
            (root / "audit/source_inventory.json").write_text(json.dumps({"release_allowed": True}), encoding="utf-8")
            (root / "prerequisites/requirement_groups.jsonl").write_text("", encoding="utf-8")
            report = ReleaseValidator().validate(root)
            self.assertFalse(report["valid"])
            self.assertIn("dangling_endpoint", {row["code"] for row in report["errors"]})

    def test_hint_preserves_the_open_item_action(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "lesson.md"
            material.write_text("# Lesson\nObjective: Explain the concept.\n", encoding="utf-8")
            spec = ProjectSpec.from_dict({
                "schema_version": "adaptive-project:v1", "project_id": "hint-state",
                "title": "Hint State", "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": "https://creativecommons.org/licenses/by/4.0/"}],
            })
            release = AdaptiveCourseCompiler().compile(spec, root / "release", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(release, root), root / "generated",
                                               allow_draft=True)
            serve = plugin / "scripts" / "serve.py"
            old_argv = sys.argv
            old_state = os.environ.get("ADAPTIVE_STATE_DIR")
            old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(plugin / "artifacts" / "serving")]
                os.environ["ADAPTIVE_STATE_DIR"] = str(root / "state")
                os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("hint_runtime", serve)
                module = importlib.util.module_from_spec(module_spec)
                module_spec.loader.exec_module(module)
                started = module.tutor.start()
                session = started["session_id"]
                item = module.tutor.onboard(session, started["next_action"]["action_id"], {}, "onboard")["next_action"]
                hinted = module.tutor.hint(session, item["action_id"], 1)["next_action"]
                response = module.tutor.response(session, item["action_id"], "my answer", "response")
            finally:
                sys.argv = old_argv
                if old_state is None: os.environ.pop("ADAPTIVE_STATE_DIR", None)
                else: os.environ["ADAPTIVE_STATE_DIR"] = old_state
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft

        self.assertEqual(hinted["action_id"], item["action_id"])
        self.assertEqual(hinted["kind"], "present_item")
        self.assertEqual(response["next_action"]["kind"], "judge_response")

    def test_runtime_enforces_session_idempotency_private_actions_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(self.fixture_spec(root, "runtime-contract"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            serve = plugin / "scripts/serve.py"; release = plugin / "artifacts/serving"
            old_argv = sys.argv; old_state = os.environ.get("ADAPTIVE_STATE_DIR"); old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(release)]
                os.environ["ADAPTIVE_STATE_DIR"] = str(root / "state")
                os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("contract_runtime", serve)
                module = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
                tutor = module.tutor; started = tutor.start(); session = started["session_id"]
                self.assertNotIn("reset_token", json.dumps(started))
                with self.assertRaisesRegex(ValueError, "private fields"):
                    tutor.action("present_item", {"nested": {"rubric": []}}, True)
                with self.assertRaisesRegex(ValueError, "invalid session"):
                    tutor.onboard("wrong", started["next_action"]["action_id"], {}, "event:wrong")
                onboarding_action_id = started["next_action"]["action_id"]
                first = tutor.onboard(session, onboarding_action_id, {}, "event:onboard")
                self.assertEqual(first, tutor.onboard(session, onboarding_action_id, {}, "event:onboard"))
                with self.assertRaisesRegex(ValueError, "different request"):
                    tutor.onboard(session, "ignored", {"goal": "different"}, "event:onboard")
                current = first
                for index in range(2):
                    item = current["next_action"]
                    current = tutor.response(session, item["action_id"], "A grounded answer", f"event:response:{index}")
                    private = current["next_action"]; self.assertFalse(private["safe_to_show_student"])
                    current = tutor.artifact(session, private["action_id"], {"score": .8, "rationale": "first"}, f"event:judge:{index}")
                    verify = current["next_action"]
                    current = tutor.artifact(session, verify["action_id"], {"score": .85, "rationale": "second"}, f"event:verify:{index}")
                self.assertEqual(current["next_action"]["kind"], "present_recommendations")
                recommendation = current["next_action"]["payload"]
                selected = tutor.select(session, recommendation["recommendation_id"],
                                        recommendation["skills"][0]["skill_id"], "event:select")
                self.assertEqual(selected, tutor.select(session, recommendation["recommendation_id"],
                                                        recommendation["skills"][0]["skill_id"],
                                                        "event:select"))
                lesson_action = selected["next_action"]
                with self.assertRaisesRegex(ValueError, "exactly one lesson"):
                    tutor.artifact(session, lesson_action["action_id"], {"lesson": "text", "extra": True}, "event:bad-lesson")
                self.assertEqual(tutor.start()["next_action"], lesson_action)
                practice = tutor.artifact(session, lesson_action["action_id"], {"lesson": "Grounded lesson."}, "event:lesson")
                open_action = practice["next_action"]
                self.assertEqual(open_action["payload"]["lesson"], "Grounded lesson.")
                hinted = tutor.hint(session, open_action["action_id"], 1)["next_action"]
                self.assertEqual(hinted["action_id"], open_action["action_id"])
                restart_action = tutor.start()["next_action"]
                self.assertEqual(restart_action["payload"]["lesson"], "Grounded lesson.")
                tutor.db.close()
                restarted = module.Tutor(release, module.database_path)
                self.assertEqual(restarted.start()["next_action"], restart_action)
                self.assertTrue(restarted.progress(session)["provisional"])
                self.assertEqual(module.database_path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(module.database_path.parent.stat().st_mode & 0o777, 0o700)
                with self.assertRaisesRegex(ValueError, "confirmation phrase"):
                    restarted.reset("reset")
                self.assertTrue(restarted.reset(module.RESET_CONFIRMATION)["reset"])
            finally:
                sys.argv = old_argv
                if old_state is None: os.environ.pop("ADAPTIVE_STATE_DIR", None)
                else: os.environ["ADAPTIVE_STATE_DIR"] = old_state
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft

    def test_runtime_withholds_source_questions_and_answers_from_lesson_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            material = root / "lesson.md"
            material.write_text(
                "# Safe Lesson\nObjective: Explain the central concept.\n"
                "Question: State the private assessment response.\n"
                "Answer: ORANGE-KEY-9173\n", encoding="utf-8")
            snapshot = root / "license.html"
            snapshot.write_text("CC BY 4.0", encoding="utf-8")
            spec = ProjectSpec.from_dict({"schema_version": "adaptive-project:v1",
                "project_id": "lesson-redaction", "title": "Lesson Redaction",
                "subject": "testing", "language": "en", "audience": "learners",
                "sources": [{"path": str(material), "license": "CC-BY-4.0",
                "license_evidence": str(snapshot),
                "license_evidence_snapshot": str(snapshot)}]})
            draft = AdaptiveCourseCompiler().compile(spec, root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            serve = plugin / "scripts/serve.py"; release = plugin / "artifacts/serving"
            old_argv = sys.argv; old_state = os.environ.get("ADAPTIVE_STATE_DIR")
            old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(release)]
                os.environ["ADAPTIVE_STATE_DIR"] = str(root / "state")
                os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("redaction_runtime", serve)
                module = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
                tutor = module.tutor; started = tutor.start(); session = started["session_id"]
                tutor.onboard(session, started["next_action"]["action_id"], {}, "event:onboard")
                recommendation = tutor._recommend()["next_action"]
                selected = tutor.select(session, recommendation["payload"]["recommendation_id"],
                                        recommendation["payload"]["skills"][0]["skill_id"],
                                        "event:select")
            finally:
                sys.argv = old_argv
                if old_state is None: os.environ.pop("ADAPTIVE_STATE_DIR", None)
                else: os.environ["ADAPTIVE_STATE_DIR"] = old_state
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft

        private_payload = json.dumps(selected["next_action"]["payload"])
        self.assertFalse(selected["next_action"]["safe_to_show_student"])
        self.assertNotIn("ORANGE-KEY-9173", private_payload)
        self.assertNotIn("State the private assessment response", private_payload)

    def test_runtime_counts_later_success_on_an_item_that_was_initially_missed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "later-mastery"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            serve = plugin / "scripts/serve.py"; release = plugin / "artifacts/serving"
            old_argv = sys.argv; old_state = os.environ.get("ADAPTIVE_STATE_DIR")
            old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(release)]
                os.environ["ADAPTIVE_STATE_DIR"] = str(root / "state")
                os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("mastery_runtime", serve)
                module = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
                tutor = module.tutor
                item_ids = [row["item_id"] for row in tutor.q]
                for item_id in item_ids:
                    tutor.set("pending_response", {"item_id": item_id, "phase": "learning", "hints": 0})
                    tutor._record_score(item_id, 0.0, .85)
                for item_id in item_ids:
                    tutor.set("pending_response", {"item_id": item_id, "phase": "learning", "hints": 0})
                    tutor._record_score(item_id, 1.0, .85)
                mastery = tutor.db.execute("SELECT successes FROM mastery").fetchone()[0]
            finally:
                sys.argv = old_argv
                if old_state is None: os.environ.pop("ADAPTIVE_STATE_DIR", None)
                else: os.environ["ADAPTIVE_STATE_DIR"] = old_state
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft

        self.assertEqual(mastery, 2)

    def test_runtime_rejects_a_tampered_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(self.fixture_spec(root, "tamper-test"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            release = plugin / "artifacts/serving"
            (release / "graph/nodes.jsonl").write_text((release / "graph/nodes.jsonl").read_text() + "\n")
            serve = plugin / "scripts/serve.py"
            old_argv = sys.argv; old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(release)]; os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("tampered_runtime", serve)
                module = importlib.util.module_from_spec(module_spec)
                with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                    module_spec.loader.exec_module(module)
            finally:
                sys.argv = old_argv
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft

    def test_validator_and_runtime_reject_unlisted_or_traversing_release_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "ledger-coverage"), root / "draft", FixtureInference())
            (draft.path / "unlisted.txt").write_text("not authenticated", encoding="utf-8")
            report = ReleaseValidator().validate(draft.path)
            self.assertIn("unlisted_release_file", {row["code"] for row in report["errors"]})

            (draft.path / "unlisted.txt").unlink()
            ledger = draft.path / "checksums.sha256"
            ledger.write_text(ledger.read_text(encoding="utf-8") + "0" * 64 + "  ../escape\n",
                              encoding="utf-8")
            report = ReleaseValidator().validate(draft.path)
            self.assertIn("invalid_checksum_entry", {row["code"] for row in report["errors"]})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = AdaptiveCourseCompiler().compile(
                self.fixture_spec(root, "runtime-ledger"), root / "draft", FixtureInference())
            plugin = PluginPackager().package(self.prepare_v3(draft, root), root / "generated",
                                               allow_draft=True)
            release = plugin / "artifacts/serving"
            (release / "rogue.json").write_text("{}", encoding="utf-8")
            serve = plugin / "scripts/serve.py"
            old_argv = sys.argv; old_draft = os.environ.get("ADAPTIVE_ALLOW_DRAFT")
            try:
                sys.argv = [str(serve), str(release)]
                os.environ["ADAPTIVE_ALLOW_DRAFT"] = "1"
                module_spec = importlib.util.spec_from_file_location("unlisted_runtime", serve)
                module = importlib.util.module_from_spec(module_spec)
                with self.assertRaisesRegex(RuntimeError, "exact release files"):
                    module_spec.loader.exec_module(module)
            finally:
                sys.argv = old_argv
                if old_draft is None: os.environ.pop("ADAPTIVE_ALLOW_DRAFT", None)
                else: os.environ["ADAPTIVE_ALLOW_DRAFT"] = old_draft


if __name__ == "__main__":
    unittest.main()
