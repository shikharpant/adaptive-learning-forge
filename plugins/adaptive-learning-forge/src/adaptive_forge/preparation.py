from __future__ import annotations

import hashlib
import json
import shutil
import secrets
from pathlib import Path


def canonical_sha256(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", encoding="utf-8")


def write_jsonl(path: Path, values: list[dict], *, key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(values, key=lambda row: row[key])
    path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                            for row in ordered), encoding="utf-8")


def immutable_copy(source: str | Path, output: str | Path) -> tuple[Path, Path]:
    source_path, output_path = Path(source), Path(output)
    if not source_path.is_dir():
        raise ValueError(f"release does not exist: {source_path}")
    if output_path.exists():
        raise ValueError(f"output already exists: {output_path}")
    staging = output_path.with_name(f".{output_path.name}.building-{secrets.token_hex(6)}")
    shutil.copytree(source_path, staging)
    return source_path, staging


def commit_immutable_copy(staging: Path, output: str | Path) -> Path:
    output_path = Path(output)
    if output_path.exists():
        raise ValueError(f"output already exists: {output_path}")
    staging.rename(output_path)
    return output_path


def write_nested_checksums(bundle: Path) -> None:
    rows = []
    for path in sorted(row for row in bundle.rglob("*")
                       if row.is_file() and row.name != "checksums.sha256"):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append(f"{digest}  {path.relative_to(bundle).as_posix()}")
    (bundle / "checksums.sha256").write_text("\n".join(rows) + "\n", encoding="utf-8")


def inference_metadata(inference, role: str) -> dict:
    identity = inference.release_identity()
    configured = identity.get("roles", {}).get(role, {})
    return {"provider": identity.get("provider", type(inference).__name__),
            "policy_version": identity.get("policy_version", "unknown"),
            "role": role, **configured}


def serving_evidence_sha256(record: dict) -> str:
    """Hash the path-sanitized evidence representation shipped to learners."""
    value = dict(record)
    source_path = value.pop("source_path", None)
    if source_path and "source_ref" not in value:
        value["source_ref"] = f"source:{Path(source_path).name}"
    return canonical_sha256(value)
