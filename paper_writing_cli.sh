#!/bin/bash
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

set -eu
cd "$(dirname "$0")"
python_bin="${PYTHON_BIN:-paper/bin/python}"
if [ ! -x "$python_bin" ]; then python_bin=python3; fi
if [ "$#" -eq 0 ]; then
    set -- --raw_materials_dir datasets/cvpr2025/papers/cvpr2025_0b62029e18/raw_materials \
        --latex_template_dir templates/cvpr2025 --use_plotting true --plotting_max_critic_rounds 1
fi
exec "$python_bin" -u paper_writing_cli.py "$@"
