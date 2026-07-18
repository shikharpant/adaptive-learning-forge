from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath


CHECKSUM_LEDGER = "checksums.sha256"
_CHECKSUM = re.compile(r"^[a-f0-9]{64}$")
MAX_CHECKSUM_LEDGER_BYTES = 10 * 1024 * 1024
MAX_RELEASE_FILES = 100_000


def file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_checksum_ledger(root: str | Path) -> tuple[list[dict], str | None]:
    """Verify a complete, traversal-safe checksum ledger for a release tree."""
    root = Path(root).resolve()
    ledger = root / CHECKSUM_LEDGER
    if not ledger.is_file():
        return [{"code": "missing_checksum_ledger"}], None
    try:
        ledger_bytes = ledger.read_bytes()
        if len(ledger_bytes) > MAX_CHECKSUM_LEDGER_BYTES:
            return [{"code": "checksum_ledger_too_large"}], None
        ledger_text = ledger_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return [{"code": "invalid_checksum_ledger"}], None

    issues: list[dict] = []
    declared: dict[str, str] = {}
    for number, line in enumerate(ledger_text.splitlines(), 1):
        expected, separator, relative = line.partition("  ")
        pure = PurePosixPath(relative)
        invalid_path = (not relative or pure.is_absolute() or ".." in pure.parts
                        or "\\" in relative or relative == CHECKSUM_LEDGER)
        if not separator or not _CHECKSUM.fullmatch(expected) or invalid_path:
            issues.append({"code": "invalid_checksum_entry", "line": number})
            continue
        normalized = pure.as_posix()
        if normalized in declared:
            issues.append({"code": "duplicate_checksum_entry", "path": normalized})
            continue
        declared[normalized] = expected

    actual = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.name != CHECKSUM_LEDGER
    }
    if len(actual) > MAX_RELEASE_FILES or len(declared) > MAX_RELEASE_FILES:
        return [{"code": "release_file_count_exceeded"}], None
    for relative in sorted(actual - set(declared)):
        issues.append({"code": "unlisted_release_file", "path": relative})
    for relative in sorted(set(declared) - actual):
        issues.append({"code": "missing_release_file", "path": relative})
    for relative in sorted(actual & set(declared)):
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            issues.append({"code": "checksum_path_escape", "path": relative})
            continue
        try:
            matches = file_fingerprint(target) == declared[relative]
        except OSError:
            matches = False
        if not matches:
            issues.append({"code": "checksum_mismatch", "path": relative})
    return issues, hashlib.sha256(ledger_bytes).hexdigest()
