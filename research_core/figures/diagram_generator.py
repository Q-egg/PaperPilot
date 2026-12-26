# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Plan and render a scientific illustration with optional reference examples."""

import base64
import json
import os
from pathlib import Path

import json_repair

from research_core.config.constants import PROJECT_ROOT
from research_core.llm.llm_client import call_llm_with_contents, call_llm_with_text_prompt
from research_core.llm.providers.deepseek import file_image, image_part
from research_core.llm.providers.qwen_image import generate_image_with_qwen
from research_core.manuscript.language import language_instruction
from research_core.prompts import diagram_prompt as prompts
from research_core.runtime.reliability import GatewayError, write_slot

from .figure_refiner import critique


def _materials(plan, inputs):
    source = plan.get("data_source", "")
    materials = {"idea_sparse.md": inputs["goal"], "experimental_log.md": inputs["experimental_log"]}
    source = source.casefold() if isinstance(source, str) else ""
    chosen = [
        name
        for name, token in (("idea_sparse.md", "idea"), ("experimental_log.md", "experiment"))
        if token in source
    ]
    return "".join(f"\n--- {k} ---\n{materials[k]}" for k in chosen or materials)


def _examples(directory, context, intent, model):
    index = directory / "ref.json"
    if not index.is_file():
        return []
    records = json.loads(index.read_text(encoding="utf-8"))[:200]
    query = [
        f"**Target Input**\n- Caption: {intent}\n- Methodology section: {context}\n\n**Candidate Pool**"
    ]
    for i, record in enumerate(records, 1):
        query.append(
            f"Candidate Diagram {i}:\n- Diagram ID: {record['id']}\n"
            f"- Caption: {record.get('visual_intent', record.get('caption', ''))}\n"
            f"- Methodology section: {record.get('content', '')}"
        )
    query.append("Select the Top 10 most relevant examples.")
    reply = call_llm_with_text_prompt(
        "\n".join(query),
        model,
        return_json=False,
        generation_configs={"system_instruction": prompts.RETRIEVER},
    )
    parsed = json_repair.loads(reply["parsed_response"])
    ids = parsed.get("top10_diagrams", []) if isinstance(parsed, dict) else []
    if not isinstance(ids, list):
        return []
    by_id = {item["id"]: item for item in records}
    return [by_id[i] for i in ids[:10] if isinstance(i, (int, str)) and i in by_id]


def _description(directory, context, intent, model, lang, instructions):
    contents = []
    for i, item in enumerate(_examples(directory, context, intent, model), 1):
        contents.append(
            {
                "type": "text",
                "text": (
                    f"Example {i}:\nMethodology Section: {item['content']}\n"
                    f"Diagram Caption: {item.get('visual_intent', item.get('caption', ''))}\nReference Diagram: "
                ),
            }
        )
        path = (directory / item.get("path_to_gt_image", "")).resolve()
        if path.is_relative_to(directory.resolve()) and path.is_file():
            contents.append(file_image(path))
    contents.append(
        {
            "type": "text",
            "text": (
                "Now, based on the following methodology section and diagram caption, "
                "provide a detailed description for the figure to be generated.\n"
                f"Methodology Section: {context}\nDiagram Caption: {intent}\n"
                "Detailed description of the target figure to be generated (do not include figure titles):"
            ),
        }
    )
    reply = call_llm_with_contents(
        contents,
        model,
        return_json=False,
        generation_configs={"system_instruction": prompts.PLANNER + instructions + lang},
    )
    return reply["parsed_response"].strip()


def _render(plan, description, inputs, iteration=0, image=None):
    prompt = (
        f"{prompts.VISUALIZER}\n{description}\n"
        "Use a clean white background, no figure title or caption. "
        "Follow the specified labels and connections exactly. "
        + (
            "Draw all readable text in Simplified Chinese (简体中文), except model names and formulas."
            if inputs["language"] == "zh"
            else "Draw all readable text in English."
        )
    )
    if image:
        prompt += " Edit the supplied figure according to the description, keeping correct parts intact."
    with write_slot(plan["figure_id"], iteration):
        return generate_image_with_qwen(
            prompt, inputs["image_model"], plan.get("aspect_ratio", "16:9"), image
        )


def generate_diagram(plan, inputs, *, instructions="", count=None, selection=None, usage=None):
    context = _materials(plan, inputs)
    intent = f"Title: {plan.get('title', '')}\nObjective: {plan.get('objective', '')}"
    # Extra guidance must fit alongside the selected source material. Without a
    # Skill, keep the existing diagram prompt and its provider limits unchanged.
    if count and (instructions or (selection and selection.skills)):
        from research_core.memory import ContextOverflow
        from research_core.prompts.system_prompt import PROMPT_LIMITS

        budget = inputs.get("prompt_limits", {}).get("plot", PROMPT_LIMITS["plot"])
        if selection and selection.skills:
            extra, report = selection.render(count=count, budget=max(0, budget - count(context + intent)))
            instructions += extra
            if usage is not None:
                usage.append({"operation": "diagram", **report})
        required = count(context + intent + instructions)
        if required > budget:
            raise ContextOverflow(required, budget)
    model = inputs["model"]
    language = inputs["language"]
    lang = language_instruction(language)
    resources = Path(os.getenv("PAPER_DIAGRAM_RESOURCES") or PROJECT_ROOT.parent / "PaperBanana")
    directory = resources / "data" / "PaperBananaBench" / "diagram"
    guide = resources / "style_guides" / "neurips2025_diagram_style_guide.md"
    style = guide.read_text(encoding="utf-8") if guide.is_file() else ""
    plan_text = _description(directory, context, intent, model, lang, instructions)
    styled = call_llm_with_text_prompt(
        f"Detailed Description: {plan_text}\nStyle Guidelines: {style}\n"
        f"Methodology Section: {context}\nDiagram Caption: {intent}\nYour Output:",
        model,
        return_json=False,
        generation_configs={"system_instruction": prompts.STYLIST + lang},
    )
    description = styled["parsed_response"].strip()
    image = _render(plan, description, inputs)
    for iteration in range(1, inputs["critic_rounds"] + 1):
        try:
            revised, suggestions = critique(context, intent, description, image, model, language)
            if suggestions.strip() == "No changes needed.":
                break
            updated = _render(plan, revised, inputs, iteration, image)
            if updated:
                image, description = updated, revised
        except GatewayError:
            # Never hide a cancelled task or a paid operation with an uncertain receipt.
            raise
        except (ValueError, TypeError, KeyError, OSError, RuntimeError):
            # Optional criticism failed. Keep the last complete illustration.
            break

    prompt = prompts.CAPTION.format(raw_content=context, description=intent, figure_desc=description)
    contents = [{"type": "text", "text": prompt}, image_part(base64.b64decode(image), "image/png")]
    reply = call_llm_with_contents(
        contents,
        model,
        return_json=False,
        generation_configs={"system_instruction": lang, "temperature": 0.5},
    )
    caption = reply["parsed_response"].strip()
    for prefix in ("Caption:", "**Caption:**", "图注："):
        caption = caption.removeprefix(prefix).strip()
    description = description.removeprefix("Detailed Description:").removeprefix(
        "**Detailed Description:**"
    )
    return {"caption": caption, "description": description.strip(), "base64_img": image}
