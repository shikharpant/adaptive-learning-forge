from __future__ import annotations

import hashlib
import re
from typing import Iterable, Mapping


def evidence_id(project_id: str, source_index: int, block_index: int) -> str:
    return f"evidence:{project_id}:{source_index}:block:{block_index}"


def build_evidence_records(project_id: str, source_index: int, parsed, *, source_path: str,
                           source_sha256: str, license_name: str) -> list[dict]:
    records = []
    for index, block in enumerate(parsed.evidence_blocks, 1):
        excerpt = block["excerpt"]
        records.append({
            "id": evidence_id(project_id, source_index, index),
            "source_path": source_path,
            "source_sha256": source_sha256,
            "excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
            "excerpt": excerpt,
            "locator": block["locator"],
            "heading": block["heading"],
            "license": license_name,
        })
    return records


def retrieve_evidence(query: str, records: Iterable[Mapping], *, limit: int = 4) -> list[dict]:
    """Deterministic lexical retrieval with stable tie-breaking."""
    terms = set(re.findall(r"[a-z0-9]+", query.lower()))
    ranked = []
    for record in records:
        text = f"{record.get('heading', '')} {record.get('excerpt', '')}".lower()
        words = set(re.findall(r"[a-z0-9]+", text))
        overlap = len(terms & words)
        exact = int(query.strip().lower() in text)
        ranked.append(((exact, overlap, -len(text), str(record.get("id"))), dict(record)))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    selected = [record for score, record in ranked if score[0] or score[1]][:limit]
    return selected or [record for _, record in ranked[:1]]


def nested_evidence_ids(value) -> set[str]:
    if isinstance(value, dict):
        found = set(value.get("evidence_ids", []))
        for child in value.values():
            found.update(nested_evidence_ids(child))
        return found
    if isinstance(value, list):
        found = set()
        for child in value:
            found.update(nested_evidence_ids(child))
        return found
    return set()
