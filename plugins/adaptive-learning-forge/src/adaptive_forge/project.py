from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


PROJECT_SCHEMA_VERSION = "adaptive-project:v1"
DEFAULT_MODEL_ROLES = {
    "worker": {"model": "luna", "effort": "medium"},
    "judge": {"model": "sol", "effort": "low"},
    "adjudicator": {"model": "sol", "effort": "high"},
}
SOURCE_FIELDS = {"path", "url", "license", "license_evidence", "license_evidence_snapshot"}
ANNOTATION_LICENSES = {"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0"}


def _slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not result or len(result) > 45:
        raise ValueError("project_id must be a non-empty hyphen-case identifier of at most 45 characters")
    return result


def _label(value: object, field_name: str, *, maximum: int = 240) -> str:
    text = str(value or "").strip()
    if (not text or len(text) > maximum or any(ord(character) < 32 for character in text)
            or "\n" in text or "\r" in text):
        raise ValueError(f"{field_name} must be a single printable line of at most {maximum} characters")
    return text


@dataclass(frozen=True)
class ProjectSpec:
    project_id: str
    title: str
    subject: str
    audience: str
    sources: tuple[dict, ...]
    language: str = "en"
    annotation_license: str = "CC-BY-4.0"
    model_roles: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_MODEL_ROLES)))
    release_policy: str = "model-qualified-low-stakes"
    schema_version: str = PROJECT_SCHEMA_VERSION

    @classmethod
    def from_dict(cls, value: Mapping) -> "ProjectSpec":
        if value.get("schema_version") != PROJECT_SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {PROJECT_SCHEMA_VERSION}")
        language = str(value.get("language", "en"))
        if language != "en":
            raise ValueError("adaptive-learning-forge v1 supports English corpora only")
        project_id = _slug(str(value.get("project_id", "")))
        title = _label(value.get("title"), "title")
        subject = _label(value.get("subject"), "subject")
        audience = _label(value.get("audience"), "audience", maximum=500)
        sources = value.get("sources")
        if not isinstance(sources, list) or not sources or len(sources) > 1000:
            raise ValueError("sources must be a non-empty array of at most 1000 records")
        normalized_sources = []
        seen_locations = set()
        for source in sources:
            if not isinstance(source, Mapping):
                raise ValueError("each source must be an object")
            location = str(source.get("path") or source.get("url") or "").strip()
            if not location:
                raise ValueError("each source needs a path or URL")
            if location in seen_locations:
                raise ValueError(f"duplicate source location: {location}")
            unknown = set(source) - SOURCE_FIELDS
            if unknown:
                raise ValueError(f"unsupported source fields: {sorted(unknown)}")
            for field_name, field_value in source.items():
                if (field_value is not None
                        and (not isinstance(field_value, str) or "\x00" in field_value)):
                    raise ValueError(f"source {field_name} must be text without NUL bytes")
            seen_locations.add(location)
            normalized_sources.append(dict(source))
        roles = json.loads(json.dumps(DEFAULT_MODEL_ROLES))
        roles.update(value.get("model_roles") or {})
        expected = DEFAULT_MODEL_ROLES
        if roles != expected:
            raise ValueError("v1 model authority is fixed to Luna medium, Sol low, and Sol high")
        release_policy = str(value.get("release_policy", "model-qualified-low-stakes"))
        if release_policy != "model-qualified-low-stakes":
            raise ValueError("v1 release_policy must be model-qualified-low-stakes")
        annotation_license = str(value.get("annotation_license", "CC-BY-4.0"))
        if annotation_license not in ANNOTATION_LICENSES:
            raise ValueError(f"annotation_license must be one of {sorted(ANNOTATION_LICENSES)}")
        unknown_project_fields = set(value) - {
            "schema_version", "project_id", "title", "subject", "language", "audience",
            "sources", "annotation_license", "model_roles", "release_policy",
        }
        if unknown_project_fields:
            raise ValueError(f"unsupported project fields: {sorted(unknown_project_fields)}")
        return cls(
            project_id=project_id,
            title=title,
            subject=subject,
            audience=audience,
            sources=tuple(normalized_sources),
            language=language,
            annotation_license=annotation_license,
            model_roles=roles,
            release_policy=release_policy,
        )

    @classmethod
    def load(cls, path: str | Path) -> "ProjectSpec":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "title": self.title,
            "subject": self.subject,
            "language": self.language,
            "audience": self.audience,
            "sources": list(self.sources),
            "annotation_license": self.annotation_license,
            "model_roles": self.model_roles,
            "release_policy": self.release_policy,
        }
