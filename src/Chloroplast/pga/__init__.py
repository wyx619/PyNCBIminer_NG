"""PGA2: reference-based plastid genome annotation in Python."""

from .config import AnnotationConfig, ConfigurationError, CoverageRange
from .pipeline import annotate, execution_plan, preflight

__all__ = [
    "AnnotationConfig",
    "ConfigurationError",
    "CoverageRange",
    "annotate",
    "execution_plan",
    "preflight",
]
__version__ = "2.1.0"
