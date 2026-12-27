from .literature_prompt import SEARCH_SCOPE

INSTRUCTION = (
    """Design a scientific paper from the goal and experimental log. Plan each section's
scope, """
    + SEARCH_SCOPE
    + """ and only the essential figures.
Return JSON {"title":"...", "sections":{"abstract":"...", "introduction":"...", "related":"...",
"method":"...", "experiments":"...", "conclusion":"..."}, "queries":["up to 4 academic terms"],
"plotting_plan":[{"figure_id":"ascii_id","plot_type":"plot or diagram","title":"...",
"objective":"...", "aspect_ratio":"16:9","data_source":"experimental_log.md or idea.md"}]}.
Use these exact six section ids. For numeric plots never invent data.
The title must use the method names given in the experimental log. Do not relabel a method
as a mechanism described in background literature. When the mapping is unknown, keep the
title neutral. Give short section-specific directions, not draft paragraphs. Respect the
author's rules for sentence count, citation placement and where measurements may appear."""
)
