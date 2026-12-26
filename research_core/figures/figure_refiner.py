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

"""Review the generated illustration and suggest a new description when needed."""

import base64

import json_repair

from research_core.llm.llm_client import call_llm_with_contents
from research_core.llm.providers.deepseek import image_part
from research_core.manuscript.language import language_instruction
from research_core.prompts import diagram_prompt


def critique(raw_content, description, figure_desc, base64_image, model_name, paper_language):
    system_prompt = diagram_prompt.CRITIC
    critique_target = "Target Diagram for Critique:"
    context_labels = ["Methodology Section", "Figure Caption"]
    contents = [{"type": "text", "text": critique_target}]
    if base64_image:
        contents.append(image_part(base64.b64decode(base64_image), "image/png"))

    user_prompt = f"\nDetailed Description: {figure_desc}\n{context_labels[0]}: {raw_content}\n{context_labels[1]}: {description}\nYour Output:"
    contents.append({"type": "text", "text": user_prompt})

    response_dict = call_llm_with_contents(
        contents=contents,
        model_name=model_name,
        generation_configs={"system_instruction": system_prompt + language_instruction(paper_language)},
        return_json=False,
    )

    eval_result = json_repair.loads(response_dict["parsed_response"])
    if not isinstance(eval_result, dict) or not eval_result.get("critic_suggestions"):
        raise ValueError("Missing figure critic feedback.")
    critic_suggestions = eval_result.get("critic_suggestions", "No changes needed.")
    revised_description = eval_result.get("revised_description", "No changes needed.")

    if not isinstance(critic_suggestions, str) or not isinstance(revised_description, str):
        raise ValueError("Invalid illustration feedback")
    if not revised_description.strip() or revised_description.strip() == "No changes needed.":
        revised_description = figure_desc

    return revised_description, critic_suggestions
