"""Entry point shared by HTTP jobs, CLI and Streamlit."""

from .project_service import Project

__all__ = ["Project"]
