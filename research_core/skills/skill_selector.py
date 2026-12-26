"""Match explicit model operations without granting tool access or invoking a model."""

from research_core.mcp.permissions import allowed_tools

MODEL_AGENTS = {
    "intent": "intent_agent",
    "rewrite": "rewrite_agent",
    "outline": "outline_agent",
    "plot": "plotting_agent",
    "write": "writing_agent",
    "review": "review_agent",
    "revise": "revision_agent",
}


def select_skills(skills, operation):
    agent = MODEL_AGENTS.get(operation)
    allowed = allowed_tools(operation)
    return tuple(
        skill for skill in skills if agent in skill.agents and allowed.issuperset(skill.required_tools)
    )
