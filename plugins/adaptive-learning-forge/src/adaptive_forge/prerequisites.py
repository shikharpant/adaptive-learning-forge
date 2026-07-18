from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class RequirementGroup:
    id: str
    dependent_skill_id: str
    mode: str
    member_skill_ids: tuple[str, ...]
    strength: str
    evidence_ids: tuple[str, ...]
    review_status: str

    @classmethod
    def from_dict(cls, value: Mapping) -> "RequirementGroup":
        mode = value.get("mode")
        if mode not in {"all_of", "any_of"}:
            raise ValueError("requirement mode must be all_of or any_of")
        members = tuple(dict.fromkeys(str(item) for item in value.get("member_skill_ids", ())))
        if not members or str(value.get("dependent_skill_id")) in members:
            raise ValueError("requirement groups need non-self member skills")
        if value.get("strength") not in {"hard", "soft"}:
            raise ValueError("requirement strength must be hard or soft")
        return cls(
            id=str(value["id"]), dependent_skill_id=str(value["dependent_skill_id"]),
            mode=mode, member_skill_ids=members, strength=str(value["strength"]),
            evidence_ids=tuple(str(item) for item in value.get("evidence_ids", ())),
            review_status=str(value.get("review_status", "pending")),
        )

    def satisfied_by(self, mastered_skill_ids: Iterable[str]) -> bool:
        mastered = set(mastered_skill_ids)
        if self.mode == "all_of":
            return all(skill_id in mastered for skill_id in self.member_skill_ids)
        return any(skill_id in mastered for skill_id in self.member_skill_ids)
