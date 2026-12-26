"""Bind workflow operations to their concrete agents. The graph owns stage ordering."""

from functools import partial

from research_core.skills import SkillManager
from research_core.workflow.compile_node import compile_node

from .base_agent import ask_model
from .intent_agent import IntentAgent
from .literature_agent import LiteratureAgent
from .outline_agent import OutlineAgent
from .plotting_agent import PlottingAgent
from .review_agent import ReviewAgent
from .revision_agent import RevisionAgent
from .rewrite_agent import RewriteAgent
from .writing_agent import WritingAgent


class AgentHandlers(dict):
    """Keep the installed skill policy attached when callers construct Workflow directly."""

    def __init__(self, skills, handlers):
        super().__init__(handlers)
        self.skills = skills


class AgentRegistry:
    def __init__(self, *, ask=None, skills=None):
        self.skills = skills if skills is not None else SkillManager()
        self.ask = ask or partial(ask_model, skills=self.skills)
        self.intent = IntentAgent()
        self.rewrite = RewriteAgent()

    def handlers(self):
        literature = LiteratureAgent()
        return AgentHandlers(
            self.skills,
            {
                "outline": OutlineAgent(self.ask).run,
                "search": literature.search,
                "supplement": literature.supplement,
                "plot": PlottingAgent(self.ask, self.skills).run,
                "write": WritingAgent(self.ask).run,
                "review": ReviewAgent(self.ask).run,
                "revise": RevisionAgent(self.ask).run,
                "compile": compile_node,
            },
        )
