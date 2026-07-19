"""Public interfaces for building domain-neutral adaptive-learning plugins."""

from .project import ProjectSpec
from .licensing import SourceInventory
from .prerequisites import RequirementGroup
from .qualification import QualificationPolicy
from .compiler import AdaptiveCourseCompiler, CourseBuild
from .packager import PluginPackager
from .validation import ReleaseValidator
from .remediation import RemediationRunner
from .pipeline import ProductionPipeline
from .skill_labels import SkillLabelReviewer
from .scoring_contracts import ScoringContractQualifier

__all__ = [
    "ProjectSpec", "SourceInventory", "RequirementGroup", "QualificationPolicy",
    "AdaptiveCourseCompiler", "CourseBuild", "PluginPackager",
    "ReleaseValidator", "RemediationRunner", "ProductionPipeline",
    "SkillLabelReviewer", "ScoringContractQualifier",
]
