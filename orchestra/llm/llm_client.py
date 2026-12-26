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

"""Prediction and usage accounting shared by the research agents."""

from .model_config import TEXT_MODEL
from .providers.deepseek import chat, structured_call
from .response_parser import parse_json

__all__ = ["call_llm_with_contents", "call_llm_with_text_prompt", "structured_call"]


def call_llm_with_contents(
    contents,
    model_name=TEXT_MODEL,
    generation_configs=None,
    check_parsed_response_not_none=True,
    return_json=True,
    result_parsing_func=None,
):
    config = generation_configs or {}
    raw, usage = chat(contents, model_name, config.get("system_instruction"), config.get("temperature"))
    parser = result_parsing_func or (parse_json if return_json else str)
    parsed = parser(raw)
    if check_parsed_response_not_none and parsed is None:
        raise ValueError(f"{model_name}: could not parse the model response.")
    return {"raw_response": raw, "parsed_response": parsed, "usage": usage}


def call_llm_with_text_prompt(prompt, model_name=TEXT_MODEL, **kwargs):
    return call_llm_with_contents(prompt, model_name, **kwargs)
