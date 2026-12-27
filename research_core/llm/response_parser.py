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

"""Parse structured model output with bounded JSON repairs."""

import json
import re


def _parse_repaired_json(text: str):
    text = re.sub(r"[\x00-\x1F\x7F]", "", text)
    text = re.sub(r",\s*([\]}])", r"\1", text)
    text = re.sub(r'\\(?![\\"/bfnrtu])', r"\\\\", text)
    return json.loads(text)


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
            return json.loads(json_string)
        except json.JSONDecodeError:
            try:
                return _parse_repaired_json(json_string)
            except json.JSONDecodeError:
                continue

    try:
        start_idx = response.find("{")
        end_idx = response.rfind("}")
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            return _parse_repaired_json(response[start_idx : end_idx + 1])
    except Exception:
        pass

    return None  # No valid JSON found
