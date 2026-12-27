"""Bind HTTP principals and Celery jobs to the same project-scoped components."""
from research_core.config.settings import Settings
from research_core.services.project_service import Project
from server import demo
from server.config import settings
from server.repositories.job_repository import Stores
from server.repositories.library_repository import MySQLLibrary


def open_stores(user, project, *, lease=None, register=False):
    """Bind request-scoped data access without constructing agents or a graph."""
    stores = Stores(settings().root, user, project, lease=lease)
    if register:
        stores.register(user, project)
    return stores


def open_project(user, project, *, provider="live", lease=None, options=None, register=False):
    root = settings().root
    stores = open_stores(user, project, lease=lease, register=register)
    options = dict(options or {})
    options.setdefault("data_version", "mysql-catalog-v2")
    agents = None
    if provider == "demo":
        stores.library = MySQLLibrary(demo.USER, demo.PROJECT)
        agents = demo.nodes()
        options["model"] = demo.MODEL
    return Project(root, user, project, stores=stores, settings=Settings(**options), agents=agents)
