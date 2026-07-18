# Failure recovery

- Resume only when source, configuration, prompt, schema, and model-role hashes
  still match the completed stage manifest.
- Quarantine unsupported or scanned sources with diagnostics; never invent text.
- Preserve malformed model responses in diagnostics and retry with a bounded
  smaller batch, then a singleton. Leave repeated failures excluded.
- Keep cycle-forming hard prerequisites out of serving until adjudicated.
- Keep insufficiently scored items learning-only.
- Rebuild into a new release directory after any semantic policy change.
- A failed or interrupted offline bootstrap must delete its partial environment.
  Verify the bundled wheelhouse checksums before retrying; never fall back to
  PyPI silently.
