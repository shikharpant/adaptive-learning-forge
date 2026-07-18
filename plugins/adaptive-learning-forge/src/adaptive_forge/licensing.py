from __future__ import annotations

import hashlib
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


KNOWN_REUSABLE_LICENSES = {
    "CC0-1.0", "CC-BY-3.0", "CC-BY-4.0", "CC-BY-SA-3.0", "CC-BY-SA-4.0",
    "MIT", "Apache-2.0", "public-domain", "proprietary-authorized",
}
MAX_SOURCE_BYTES = 100 * 1024 * 1024
MAX_TOTAL_SOURCE_BYTES = 500 * 1024 * 1024
MAX_LICENSE_EVIDENCE_BYTES = 2 * 1024 * 1024

_LICENSE_PATTERNS = {
    "CC0-1.0": (r"creativecommons\.org/publicdomain/zero/1\.0", r"\bcc0\b"),
    "CC-BY-3.0": (r"creativecommons\.org/licenses/by/3\.0", r"cc\s*by\s*3\.0", r"attribution\s*3\.0"),
    "CC-BY-4.0": (r"creativecommons\.org/licenses/by/4\.0", r"cc\s*by\s*4\.0", r"attribution\s*4\.0"),
    "CC-BY-SA-3.0": (r"creativecommons\.org/licenses/by-sa/3\.0", r"cc\s*by[-\s]*sa\s*3\.0"),
    "CC-BY-SA-4.0": (r"creativecommons\.org/licenses/by-sa/4\.0", r"cc\s*by[-\s]*sa\s*4\.0"),
    "MIT": (r"\bmit license\b", r"permission is hereby granted, free of charge"),
    "Apache-2.0": (r"apache license[^\n]{0,40}version 2\.0", r"apache\.org/licenses/license-2\.0"),
    "public-domain": (r"(?:is|dedicated to|released into)\s+(?:the\s+)?public domain",
                      r"creativecommons\.org/publicdomain/"),
    "proprietary-authorized": (r"permission\s+(?:is|has been)\s+granted",
                                r"authori[sz]ed\s+to\s+(?:copy|adapt|use|process|redistribute)"),
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _license_snapshot_matches(path: Path, license_name: str) -> bool:
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_LICENSE_EVIDENCE_BYTES:
            return False
        text = path.read_bytes().decode("utf-8", errors="ignore").lower()
    except OSError:
        return False
    patterns = _LICENSE_PATTERNS.get(license_name, ())
    return bool(patterns) and any(re.search(pattern, text, re.I) for pattern in patterns)


@dataclass(frozen=True)
class InventoryReport:
    records: tuple[dict, ...]

    @property
    def release_allowed(self) -> bool:
        return bool(self.records) and all(row["status"] == "ready" for row in self.records)

    @property
    def production_release_allowed(self) -> bool:
        return self.release_allowed and all(row.get("license_evidence_sha256")
                                            and row.get("license_evidence_verified")
                                            for row in self.records)

    def to_dict(self) -> dict:
        return {
            "schema_version": "adaptive-source-inventory:v1",
            "release_allowed": self.release_allowed,
            "production_release_allowed": self.production_release_allowed,
            "records": list(self.records),
        }


class SourceInventory:
    """Fail-closed source inventory; it never decides copyright from prose."""

    def inspect(self, sources: Iterable[Mapping]) -> InventoryReport:
        records = []
        total_bytes = 0
        for original in sources:
            source = dict(original)
            location = source.get("path") or source.get("url")
            if not location:
                records.append({"location": None, "status": "blocked_missing_source"})
                continue
            if source.get("url") and not source.get("path"):
                records.append({
                    "location": str(location), "status": "blocked_not_fetched",
                    "license": source.get("license"), "license_evidence": source.get("license_evidence"),
                })
                continue
            path = Path(str(location)).expanduser().resolve()
            if not path.is_file():
                records.append({"location": str(path), "status": "blocked_missing_source"})
                continue
            size = path.stat().st_size
            total_bytes += size
            license_name = str(source.get("license") or "")
            evidence = source.get("license_evidence")
            documented = license_name in KNOWN_REUSABLE_LICENSES and bool(evidence)
            snapshot = source.get("license_evidence_snapshot")
            snapshot_path = Path(str(snapshot)).expanduser().resolve() if snapshot else None
            snapshot_eligible = bool(snapshot_path and snapshot_path.is_file()
                                     and 0 < snapshot_path.stat().st_size <= MAX_LICENSE_EVIDENCE_BYTES)
            snapshot_sha = _sha256(snapshot_path) if snapshot_eligible else None
            snapshot_matches = bool(snapshot_path and snapshot_sha
                                    and _license_snapshot_matches(snapshot_path, license_name))
            if size > MAX_SOURCE_BYTES:
                status = "blocked_source_too_large"
            elif total_bytes > MAX_TOTAL_SOURCE_BYTES:
                status = "blocked_corpus_too_large"
            elif not documented:
                status = "blocked_license"
            elif snapshot and not snapshot_matches:
                status = "blocked_license_evidence_mismatch"
            else:
                status = "ready"
            records.append({
                "location": str(path),
                "status": status,
                "license": license_name or None,
                "license_evidence": evidence,
                "license_evidence_ref": f"license:{snapshot_path.name}" if snapshot_sha else None,
                "license_evidence_sha256": snapshot_sha,
                "license_evidence_verified": snapshot_matches,
                "sha256": _sha256(path),
                "bytes": size,
                "mime_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            })
        return InventoryReport(tuple(records))
