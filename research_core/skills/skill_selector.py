"""Match typed task context and server-assigned tools. Never interpret user text as a skill name."""

from dataclasses import dataclass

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


@dataclass(frozen=True)
class SkillScene:
    section: str | None = None
    plot_type: str | None = None
    language: str | None = None
    template: str | None = None
    intent: str | None = None
    has_evidence: bool | None = None
    has_figures: bool | None = None
    has_history: bool | None = None

    def matches(self, rules):
        for options, value in (
            (rules.sections, self.section),
            (rules.plot_types, self.plot_type),
            (rules.languages, self.language),
            (rules.templates, self.template),
            (rules.intents, self.intent),
        ):
            if options and value not in options:
                return False
        return all(
            required is None or required is actual
            for required, actual in (
                (rules.requires_evidence, self.has_evidence),
                (rules.requires_figures, self.has_figures),
                (rules.has_history, self.has_history),
            )
        )


def section_dependencies(inputs, outline, section):
    return inputs.get("dependencies", {}).get(
        section, outline.get("dependencies", {}).get(section, ["search", "plot"])
    )


def node_scene(operation, inputs, results, section=None, plot_type=None):
    """Base decisions on data visible to this specific call, never a sibling chapter."""
    evidence = figures = None
    if operation in {"write", "review", "revise"}:
        deps = section_dependencies(inputs, results.get("outline", {}), section)
        if operation != "write" or "search" in deps:
            citations = results.get("search", {}).get("citations", {})
            evidence = any(
                item.get("verification") != "metadata_only"
                and any(hit.get("text", "").strip() for hit in item.get("evidence", [])[:2])
                for item in citations.values()
            )
        if operation == "review" or (operation == "write" and "plot" in deps):
            figures = bool(results.get("plot", {}).get("figures"))
    return SkillScene(
        section=section,
        plot_type=plot_type,
        template=inputs.get("template"),
        language=inputs.get("language"),
        has_evidence=evidence,
        has_figures=figures,
        has_history=bool(inputs.get("history")),
    )


def select_skills(skills, operation, *, scene=None, assigned=None):
    scene = scene or SkillScene()
    role = MODEL_AGENTS.get(operation)
    allowed = allowed_tools(operation, assigned=assigned)
    return tuple(
        sorted(
            (
                skill
                for skill in skills
                if role in skill.agents
                and scene.matches(skill.conditions)
                and allowed.issuperset(skill.required_tools)
            ),
            key=lambda skill: (-skill.priority, skill.name),
        )
    )
