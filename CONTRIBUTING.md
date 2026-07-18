# Contributing

Changes should preserve the evidence-first and fail-closed release policy.
Please include regression tests for semantic-policy, graph-integrity, licensing,
runtime-state, privacy, or packaging changes.

Before opening a pull request, run:

```bash
PYTHONPATH=plugins/adaptive-learning-forge/src \
  python3.11 -m unittest discover -s tests

python3 /path/to/plugin-creator/scripts/validate_plugin.py \
  plugins/adaptive-learning-forge

python3 /path/to/skill-creator/scripts/quick_validate.py \
  plugins/adaptive-learning-forge/skills/build-adaptive-learning-mcp

cd plugins/adaptive-learning-forge/wheelhouse/macos-arm64-cp311
shasum -a 256 -c checksums.sha256
```

Do not commit source textbooks, learner databases, model caches, virtual
environments, secrets, or generated plugins containing unreviewed draft data.
