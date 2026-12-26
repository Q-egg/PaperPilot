"""Public document assembly interface."""

from .latex_compiler import compile_paper
from .latex_validator import validate_fragment
from .manuscript_builder import FIELDS, compose, template

__all__ = ["FIELDS", "compose", "template", "compile_paper", "validate_fragment"]
