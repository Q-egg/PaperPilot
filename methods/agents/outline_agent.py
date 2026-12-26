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

from utils.common_utils import load_md_file
from utils.llm_backend_utils import call_llm_with_text_prompt
from utils.paper_language import DEFAULT_PAPER_LANGUAGE, language_instruction
from utils.model_config import TEXT_MODEL
import json

from methods.prompts.outline_agent import outline_agent_system_prompt


class OutlineAgent:
    def __init__(
        self, model_name: str = TEXT_MODEL, cutoff_date: str = "2024-10",
        paper_language: str = DEFAULT_PAPER_LANGUAGE,
    ):
        self.model_name = model_name
        self.cutoff_date = cutoff_date
        self.paper_language = paper_language

    def run(
        self,
        idea_file: str,
        experimental_log_file: str,
        latex_template_file: str,
        conference_guidelines_file: str,
        output_filepath: str = None,
    ):
        materials = "\n\n".join([
            "'idea.md':\n" + load_md_file(idea_file),
            "'experimental_log.md':\n" + load_md_file(experimental_log_file),
            "'template.tex':\n" + load_md_file(latex_template_file),
            load_md_file(conference_guidelines_file),
        ])
        system = outline_agent_system_prompt.format(cutoff_date=self.cutoff_date)
        system += language_instruction(self.paper_language)
        system += (
            " Use the selected language for the outline and figure descriptions. Keep figure_id "
            "as a unique ASCII identifier, plot_type as plot or diagram, and data_source, "
            "aspect_ratio and file names unchanged. Use English academic terms for search queries."
        )
        response_dict = call_llm_with_text_prompt(
            materials, self.model_name, generation_configs={"system_instruction": system},
        )
        json_result = response_dict["parsed_response"]
        if not (isinstance(json_result, dict)
                and isinstance(json_result.get("intro_related_work_plan"), dict)
                and isinstance(json_result.get("section_plan"), list)
                and isinstance(json_result.get("plotting_plan"), list)):
            raise ValueError("Invalid outline: expected literature, section and plotting plans.")
        if output_filepath is not None:
            with open(output_filepath, "w") as f:
                json.dump(json_result, f, indent=4, ensure_ascii=False)
                print(f"outline.json output written to {output_filepath}")
        return json_result
