---
name: build-adaptive-learning-mcp
description: Build or resume a local guided adaptive-learning Codex plugin from licensed English learning material. Use when the user points Codex at an HTML, EPUB, PDF, DOCX, Markdown, text file, directory, or source URL and asks to turn it into a curriculum graph, skill catalog, diagnostic, adaptive tutor, learning MCP, or installable teaching plugin. Also use when auditing, validating, qualifying, packaging, or resuming such a build. Do not use merely to tutor from an already-built course or when source reuse and AI-processing rights are undocumented.
---

# Build Adaptive Learning MCP

Treat the forge as a release pipeline, not a one-shot prompt. Preserve source
wording, licences, checksums, and evidence before semantic normalization.

## Run the workflow

1. Resolve the supplied material and a writable output workspace.
2. Establish title, subject, audience, English language, and documented licence.
   Ask only for values that cannot be discovered. Never guess legal permission.
3. Run `scripts/adaptive-forge init`, then `inventory`. Stop on a licence,
   language, missing-source, scanned-PDF, or unsupported-format blocker.
4. Prefer `scripts/adaptive-forge run` for production; it builds immutable
   stages, reviews every serving-skill label, qualifies every primary-Q item
   into an accepted scoring contract or explicit exclusion, remediates failed
   assertions, runs the six-family blind audit, validates, and packages.
   The configured authorities are fixed:
   - Luna medium proposes every high-volume semantic assertion.
   - Sol low independently judges every assertion.
   - Sol high adjudicates rejections, uncertainty, repairs, merges, and the blind
     qualification sample.
5. If qualification fails after three remediation rounds, stop with the
   residual queue. Do not package it as production.
6. For manual stage debugging, run `build`, `review-labels`,
   `qualify-contracts`, `qualify`, `remediate`, and `validate` separately.
   `package` accepts only v3 model-qualified releases;
   `--allow-draft` is development-only.
7. Validate the generated skill and plugin with the official validators.
8. Report the draft/model-qualified status, coverage, exclusions, licences, and
   exact plugin path. Install only when the user explicitly requests it.

Read [references/pipeline.md](references/pipeline.md) before starting or
resuming a build. Read [references/licensing-policy.md](references/licensing-policy.md)
when rights are unclear. Read [references/qualification-policy.md](references/qualification-policy.md)
before qualification or release claims. Read [references/failure-recovery.md](references/failure-recovery.md)
after an interrupted or failed stage.

## Guardrails

- Parse markup and document structure deterministically; models interpret only
  normalized text and evidence.
- Never infer a hard prerequisite from curriculum order alone.
- Keep generated diagnostic items immutable, provisional, evidence-backed, and
  reviewed. Runtime variants are practice-only.
- Never silently fall back from a missing reviewed label to the semantic source
  statement. Missing labels block packaging.
- Every primary-Q item must have exactly one accepted-or-excluded contract
  disposition. Exclusions are allowed only while every skill retains at least
  two contract-ready items and diagnostic trajectories terminate safely.
- Keep primary and supporting assessment mappings distinct. Learner models use
  accepted primary mappings only.
- Never fabricate reliability, DIF, calibrated IRT parameters, or human review.
- Describe a passing automatic release as operationally production-ready for
  local low-stakes use, model-qualified, and provisional—not human-validated,
  empirically calibrated, or high-stakes ready.
- Never treat an objective alone as evidence for answer-key details. Every
  factual scoring criterion must resolve to an exact evidence block.
- Do not bundle raw source files, model caches, local databases, virtual
  environments, secrets, or absolute developer paths.
