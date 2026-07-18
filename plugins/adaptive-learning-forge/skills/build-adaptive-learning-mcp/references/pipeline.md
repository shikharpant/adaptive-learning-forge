# Pipeline

Use one hash-gated workspace per project. Never overwrite an immutable release.

The production command is:

```bash
scripts/adaptive-forge run ./adaptive-project.json \
  --workspace ./work/course --package-output ./generated
```

1. `init`: write `adaptive-project.json` with the source and documented licence.
2. `inventory`: checksum sources and enforce the fail-closed licensing gate.
3. `build`: deterministically parse content, then run objective, skill, mapping,
   assessment, and prerequisite inference through the configured authorities.
4. `remediate`: repair failed skills, mappings, scoring items, and prerequisite
   assertions through fresh Luna/Sol review, for at most three rounds.
5. `qualify`: run the blind evidence-backed Sol-high audit into a new immutable release directory.
6. `validate`: check endpoints, evidence, accepted-only serving state, primary
   Q-matrix mappings, prerequisite groups, and provisional parameter labels.
7. `package`: emit curated excerpts and an independently installable tutor only
   after all qualification families pass.

Example:

```bash
scripts/adaptive-forge init ./course.md \
  --output ./work/cell-biology/adaptive-project.json \
  --project-id cell-biology --title "Cell Biology" --subject biology \
  --audience "secondary learners" --license CC-BY-4.0 \
  --license-evidence https://creativecommons.org/licenses/by/4.0/
scripts/adaptive-forge inventory ./work/cell-biology/adaptive-project.json
scripts/adaptive-forge run ./work/cell-biology/adaptive-project.json \
  --workspace ./work/cell-biology --package-output ./generated
```

Model output must conform to the task schema. A malformed or missing judgment
never becomes accepted through fallback logic.
