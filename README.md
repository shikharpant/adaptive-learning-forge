# Adaptive Learning Forge

Adaptive Learning Forge turns documented, reusable English learning material
into a standalone guided adaptive-learning MCP and Codex tutor plugin.

Point it at HTML, EPUB, a text-based PDF, DOCX, Markdown, plain text, a directory,
or one directly downloadable source URL. The Forge preserves source evidence
and licensing, extracts atomic skills, creates reviewed teaching and assessment
mappings, enriches prerequisites, seeds provisional mastery parameters, and
reviews learner-facing skill labels, qualifies a complete scoring-contract
disposition, and packages a local stdio MCP with durable SQLite learner progress.

The model authority is fixed:

- **Luna medium** proposes high-volume semantic records.
- **Sol low** independently judges every assertion.
- **Sol high** adjudicates disagreements and performs the blind release audit.

A passing build is **model-qualified for local, low-stakes learning**. It is not
human curriculum approval, empirical psychometric calibration, or authorization
for grades, admissions, certification, or formal placement.

## Install in Codex

Clone the repository, register its marketplace, and install the plugin:

```bash
git clone https://github.com/shikharpant/adaptive-learning-forge.git
codex plugin marketplace add ./adaptive-learning-forge
codex plugin add adaptive-learning-forge@adaptive-learning-forge
```

Start a new Codex thread, then ask:

```text
$build-adaptive-learning-mcp Build an adaptive tutor from /path/to/material.
```

The Forge supports macOS Apple Silicon with CPython 3.11 for its fully offline
runtime bootstrap. Its wheelhouse is pinned and checksum-locked; bootstrap never
falls back to PyPI.

## Command-line workflow

```bash
plugins/adaptive-learning-forge/scripts/adaptive-forge init ./course.md \
  --output ./work/course/adaptive-project.json \
  --project-id course --title "Course" --subject "subject" \
  --audience "learners" --license CC-BY-4.0 \
  --license-evidence https://creativecommons.org/licenses/by/4.0/

plugins/adaptive-learning-forge/scripts/adaptive-forge inventory \
  ./work/course/adaptive-project.json

plugins/adaptive-learning-forge/scripts/adaptive-forge run \
  ./work/course/adaptive-project.json \
  --workspace ./work/course --package-output ./generated

./generated/course-adaptive-tutor/scripts/verify-installation
```

Production `run` uses immutable hash-gated stages and at most three linked
remediation rounds. Its serving-release path is:

```text
build → review-labels → qualify-contracts → six-family blind audit → validate → package
```

It packages only when skills, reviewed labels, mappings, assessment items,
qualified scoring contracts, and prerequisites all pass. Unsupported inputs, ambiguous
licensing, unresolved evidence, and failed qualification remain explicit
residuals instead of being silently accepted.

The preparation stages can also be debugged independently:

```bash
plugins/adaptive-learning-forge/scripts/adaptive-forge review-labels \
  /path/to/release --output /path/to/labelled --cache /private/model-cache

plugins/adaptive-learning-forge/scripts/adaptive-forge qualify-contracts \
  /path/to/labelled --output /path/to/prepared --cache /private/model-cache
```

Both outputs are immutable, resumable through the production pipeline, sorted
by immutable ID, and checksum-locked. Exit status 1 means unresolved qualified
work; status 2 means a structural or configuration error.

## Generated tutor

Each generated plugin is self-contained and includes:

- a Codex orchestration skill;
- an eight-tool stdio MCP server;
- curated graph, Q-matrix, reviewed-label, qualified-contract, prerequisite,
  evidence, and licence data;
- a checksum-locked offline Python wheelhouse;
- release-fingerprint-scoped SQLite learner state;
- deterministic and model-assisted scoring contracts;
- prerequisite-safe recommendations and provisional Bayesian mastery;
- a black-box installation verifier that exercises diagnostic, learning,
  privacy, idempotency, hint, progress, mastery, and restart behavior.

Raw source documents, model caches, local databases, secrets, and developer
paths are excluded from generated plugins.

## Development

```bash
python3.11 -m venv .venv
.venv/bin/pip install -e ./plugins/adaptive-learning-forge
PYTHONPATH=plugins/adaptive-learning-forge/src \
  .venv/bin/python -m unittest discover -s tests
```

Validate a serving release and the bundled wheels:

```bash
plugins/adaptive-learning-forge/scripts/adaptive-forge validate \
  /path/to/model-qualified-release

cd plugins/adaptive-learning-forge/wheelhouse/macos-arm64-cp311
shasum -a 256 -c checksums.sha256
```

Forge 0.4 introduces `adaptive-serving-release:v3`, runtime protocol v5,
`adaptive-codex-inference:v6`, and `adaptive-compiler:v10`. Existing v2 releases
remain validatable for audit, but Forge 0.4 packaging requires rebuilding them.

The 0.3.0 production dogfood created a
qualified adaptive tutor from Software Carpentry's CC BY 4.0 **Creating a
Repository** lesson and separately demonstrated the intended fail-closed path
on an insufficiently supported Shell objective. See the
[production profile](plugins/adaptive-learning-forge/PRODUCTION.md) for exact
hashes, counts, boundaries, and verification results.

## Licensing

Forge software is MIT licensed. Generated educational data, curated excerpts,
and annotations retain the compatible licences and attribution recorded in each
release. Bundled wheels retain their upstream licences. See
[data licensing](plugins/adaptive-learning-forge/LICENSE-DATA.md) and
[third-party notices](plugins/adaptive-learning-forge/wheelhouse/THIRD_PARTY.md).
