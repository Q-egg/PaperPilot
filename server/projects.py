"""Bind HTTP principals and Celery jobs to the same project-scoped components."""
from orchestra.project import Project, Settings
from . import demo
from .config import settings
from .jobs import Stores
from .library import MySQLLibrary


def open_project(user, project, *, provider="live", lease=None, options=None, register=False):
    root = settings().root
    stores = Stores(root, user, project, lease=lease)
    if register:
        stores.register(user, project)
    options = dict(options or {})
    options.setdefault("data_version", "mysql-catalog-v2")
    agents = None
    if provider == "demo":
        stores.library = MySQLLibrary(demo.USER, demo.PROJECT)
        agents = demo.nodes()
        options["model"] = demo.MODEL
    return Project(root, user, project, stores=stores, settings=Settings(**options), agents=agents)
