# Production profile

Adaptive Learning Forge is operationally production-ready for creating local,
single-learner, low-stakes adaptive tutors from documented reusable material.
`model-qualified` is a precise release state: Luna medium proposed the semantic
records, Sol low judged them, Sol high adjudicated repairs and passed every
qualification family at the configured threshold. It does not mean that a
human educator validated the course or that the psychometric model was
empirically calibrated.

## Supported release profile

- Local Codex plugin with a stdio MCP server and local SQLite learner state.
- macOS Apple Silicon and CPython 3.11.
- English HTML, EPUB, text-based PDF, DOCX, Markdown, and plain text.
- One file, a directory of supported files, or one directly downloadable URL.
- Documented source reuse and AI-processing rights with a saved licence
  snapshot.
- Atomic skills, one reviewed display label per serving skill, `teaches`,
  primary `assesses`, complete accepted-or-excluded scoring-contract
  dispositions, evidence-backed hard prerequisites, at least two accepted
  contract-ready items per serving skill, provisional Bayesian mastery, and
  prerequisite-safe recommendations.
- Offline generated-plugin bootstrap from checksum-locked pinned wheels.

The forge deterministically parses document structure before asking a model to
interpret normalized text. It keeps exact evidence excerpts, source checksums,
locators, licences, proposal/review histories, supersession lineage, model
identities, and stage hashes.

## Explicit non-goals

The current release is not approved for grades, admissions, certification,
formal placement, or other high-stakes decisions. It is not a hosted,
multi-tenant service and does not implement organization accounts, OAuth,
teacher dashboards, child-consent workflows, remote backups, or cross-device
synchronization. It does not claim empirical reliability, DIF results,
calibrated IRT parameters, or human curriculum approval.

Scanned PDFs, unsupported document templates, unavailable evidence, ambiguous
licensing, unresolved qualification families, and exhausted remediation remain
auditable residuals and block production packaging. A source URL means one
downloaded resource; this release does not crawl an entire website.

## Release lifecycle

1. `init` records the material, audience, subject, source licence, and licence
   evidence snapshot.
2. `inventory` blocks missing, unsupported, non-English, scanned, or
   insufficiently licensed sources.
3. `run` builds hash-gated immutable stages, reviews every serving label,
   qualifies every primary-Q contract disposition, performs at most three
   linked remediation rounds, runs the six-family blind Sol-high release audit,
   validates the serving graph, and packages only a qualified v3 release.
4. A resumed stage is reused only when its source, configuration, policy,
   model, schema, and output hashes still match. Otherwise a fresh workspace is
   required.
5. Generated plugins verify their serving-release and wheelhouse checksums at
   startup, migrate local state transactionally, and reserve stdout for MCP.
6. Every generated plugin includes `scripts/verify-installation`. It starts the
   real stdio server twice against temporary learner state and verifies the
   public tool contract, diagnostic and learning transitions, recursive safe
   payload protection, idempotent onboarding retry, hints, provisional mastery,
   progress, and exact restart recovery. Its synthetic scores test protocol
   behavior only; they are not course validation.

Use a new semantic version when source material, evidence, model policy,
schemas, or adaptive behavior changes. Retain the prior release and its ledgers
so learner histories remain attributable to the version that produced them.

## Privacy and operational boundaries

- Source files stay outside the generated plugin. The package contains only
  curated excerpts and their attribution/provenance records.
- Codex performs model work. Neither the forge MCP nor a generated tutor reads
  an OpenAI API key or directly calls a model API.
- Build caches can contain model interpretations and must remain private.
- Learner attempts, mastery, generated lessons, and event history are stored in
  a local SQLite database under the user's application-state directory.
- State-changing calls are idempotent, one-use actions are enforced, and
  private scoring contracts, answers, rubrics, raw responses, and reset
  confirmations are recursively excluded from student-safe payloads.
- Deleting a build cache or learner database is an operator action; no remote
  copy is created by the plugin.

## Verification

From the repository root:

```bash
PYTHONPATH=plugins/adaptive-learning-forge/src \
  python3 -m unittest discover -s tests

plugins/adaptive-learning-forge/scripts/adaptive-forge validate \
  /path/to/model-qualified-release

python3 /path/to/plugin-validator.py plugins/adaptive-learning-forge
python3 /path/to/skill-validator.py \
  plugins/adaptive-learning-forge/skills/build-adaptive-learning-mcp
```

Before distributing a generated plugin, also verify its plugin and skill
manifests, bootstrap it on a clean supported machine without network access,
run `scripts/verify-installation`, scan for absolute paths and secrets, and
confirm that no file exceeds GitHub's 100&nbsp;MB file limit.

The Forge 0.3 production dogfood used two current CC BY 4.0 Carpentries resources fetched
from their official sites on 18 July 2026. The saved **Introducing the Shell**
source had SHA-256
`15d04129e8b9d7d79c4d8d65285ec805fabc858b9b8f101b708477e450f07db4`,
and its licence snapshot had SHA-256
`9eea0fb2a7e9c95489e46f573a0b529c7320bc6ba6ba8782949c5a6f5f7ee4e1`.
The saved [Creating a Repository](https://swcarpentry.github.io/git-novice/03-create.html)
source had SHA-256
`9e1f25570f0d9d55c1f3ca5ba04ba79aa7aca3e4af80d9bab7e7b98627e21da2`,
and its official licence snapshot had SHA-256
`0bd299267108654713220cbe0bcf91305c72ea31ad58e0d5da03095b5272cb79`:

- A Software Carpentry shell lesson deliberately ended in an auditable residual
  instead of a package. One proposed skill claimed explanatory coverage that
  the source did not actually supply; Sol rejected the weak assessment repairs.
  This is the expected fail-closed behavior.
- Software Carpentry's **Creating a Repository** lesson produced a qualified
  release with 2 skills, 4 independently mapped and scored items, 1 reviewed
  prerequisite, 8 nodes, 11 edges, and 5 evidence records. Sol high rejected
  one initial mapping, linked remediation replaced the item, and all four
  original four qualification families then passed with 100% agreement and zero validation
  errors or warnings. The generated plugin bootstrapped entirely from the
  bundled wheelhouse and its real-stdio verifier passed all 8 tools, a 4-item
  diagnostic, recommendation and lesson generation, hint preservation, 8
  learning checks to provisional skill clearance, progress restoration, and
exact process-restart recovery without private-field leakage.

### Forge 0.4 dogfood

On 19 July 2026, Forge 0.4 reran the official **Creating a Repository** source.
The current source snapshot had SHA-256
`b8820e55726a8e3ad1453cd5caf5b7d8d07bc4c17af657d1bdf380a488f75a6f`;
the official licence snapshot retained SHA-256
`0bd299267108654713220cbe0bcf91305c72ea31ad58e0d5da03095b5272cb79`.
The preparation stages produced 4 accepted reviewed labels for 4 serving skills
and 8 accepted contracts for 8 eligible items, with no exclusions and complete
two-item skill coverage.

The dogfood caught a Codex structured-output compatibility defect: constant
contract fields needed explicit JSON types. After that was corrected, the blind
audit also showed that contract audits require the unchanged item and primary
mapping—not hashes alone—and that canonical evidence-record hashes must be
distinguished from excerpt-only hashes. Both are now enforced by schemas,
audit context, and regression tests.

The updated course itself ended in an auditable residual after the shared three
round remediation budget: one repaired skill retained only one accepted item.
No plugin was packaged. This is the required fail-closed behavior and is not a
claim that the current source snapshot has a production-qualified Forge 0.4
tutor.

## Licensing

The forge software and generated runtime are MIT licensed. Source-derived
evidence and project-authored educational data retain the compatible licences
and attribution recorded in each release. Bundled Python wheels retain their
upstream licences; see [THIRD_PARTY.md](wheelhouse/THIRD_PARTY.md). The MIT
software licence never relicenses source curriculum content.
