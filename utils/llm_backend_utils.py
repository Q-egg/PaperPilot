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

"""Common request formats and response parsers used by agents and evaluators."""
import json
import re
from tempfile import TemporaryDirectory

from utils.deepseek_utils import chat, file_image
from utils.model_config import TEXT_MODEL
from utils.qwen_image_utils import generate_image_with_qwen as generate_image


def parse_json(response: str):
    if not response or not isinstance(response, str):
        return None

    json_pattern = r"```json(.*?)```"
    matches = re.findall(json_pattern, response, re.DOTALL)

    if not matches:
        json_pattern = r"(\{.*\}|\[.*\])"
        matches = re.findall(json_pattern, response, re.DOTALL)

    for json_string in matches:
        json_string = json_string.strip()
        try:
            parsed_json = json.loads(json_string)
            return parsed_json
        except json.JSONDecodeError:
            try:
                json_string_clean = re.sub(r"[\x00-\x1F\x7F]", "", json_string)
                json_string_clean = re.sub(r",\s*([\]}])", r"\1", json_string_clean)
                json_string_clean = re.sub(
                    r'\\(?![\\"/bfnrtu])', r"\\\\", json_string_clean
                )

                parsed_json = json.loads(json_string_clean)
                return parsed_json
            except json.JSONDecodeError:
                continue

    try:
        start_idx = response.find("{")
        end_idx = response.rfind("}")
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            json_string = response[start_idx : end_idx + 1]
            json_string_clean = re.sub(r"[\x00-\x1F\x7F]", "", json_string)
            json_string_clean = re.sub(r",\s*([\]}])", r"\1", json_string_clean)
            json_string_clean = re.sub(
                r'\\(?![\\"/bfnrtu])', r"\\\\", json_string_clean
            )
            return json.loads(json_string_clean)
    except Exception:
        pass

    return None  # No valid JSON found


def parse_latex(text):
    match = re.search(r"```(?:latex|tex)\s*(.*?)\s*```", text, re.I | re.S)
    return (match.group(1) if match else text).strip()


def parse_revision(text):
    latex = parse_latex(text)
    worklog = parse_json(text)
    if not isinstance(worklog, dict) or latex == text.strip():
        raise ValueError("Expected a JSON worklog and a separate LaTeX code block.")
    return {"json": worklog, "latex": latex}


def call_llm_with_contents(contents, model_name=TEXT_MODEL, generation_configs=None,
                           check_parsed_response_not_none=True, return_json=True,
                           result_parsing_func=None):
    config = generation_configs or {}
    raw, usage = chat(contents, model_name, config.get("system_instruction"),
                      config.get("temperature"))
    parser = result_parsing_func or (parse_json if return_json else str)
    parsed = parser(raw)
    if check_parsed_response_not_none and parsed is None:
        raise ValueError(f"{model_name}: could not parse the model response.")
    return {"raw_response": raw, "parsed_response": parsed, "usage": usage}


def call_llm_with_text_prompt(prompt, model_name=TEXT_MODEL, **kwargs):
    return call_llm_with_contents(prompt, model_name, **kwargs)


def call_llm_with_images(prompt, images, model_name=TEXT_MODEL, **kwargs):
    if not images:
        return call_llm_with_text_prompt(prompt, model_name, **kwargs)
    content = [{"type": "text", "text": prompt}, *(file_image(image) for image in images)]
    return call_llm_with_contents(content, model_name, **kwargs)


def call_llm_with_pdf(pdf_path, prompt, model_name=TEXT_MODEL, system_instruction=None,
                      temperature=0.7, **kwargs):
    from utils.pdf_utils import load_paper, pdf_to_grid_images

    text = load_paper(pdf_path, min_size=0)
    with TemporaryDirectory() as folder:
        images = pdf_to_grid_images(pdf_path, folder, scale=1.25)
        return call_llm_with_images(
            f"Paper:\n{text}\nTask:\n{prompt}", images, model_name,
            generation_configs={"system_instruction": system_instruction, "temperature": temperature},
            **kwargs,
        )


def validate_citations(latex, citation_map, *, require_citation=False):
    """Reject keys that were not independently verified, including after revisions."""
    active = re.sub(r"(?<!\\)%[^\n]*", "", latex)
    groups = re.findall(r"\\(?:cite[a-zA-Z]*|[tT]extcite|parencite|[Cc]ite)\*?(?:\[[^\]]*\])*\s*\{([^{}]+)\}", active)
    used = {key.strip() for group in groups for key in group.split(",")}
    unknown = used.difference(citation_map)
    if unknown:
        raise ValueError(f"Unverified citation keys: {sorted(unknown)[:10]}")
    if require_citation and not used:
        raise ValueError("The literature review contained no verified citations.")
