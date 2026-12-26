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

import os
import re
from pathlib import Path
import json
import base64
from orchestra.reliability import ContextExecutor, GatewayError, write_slot

from utils.common_utils import load_md_file
from utils.model_config import IMAGE_MODEL, TEXT_MODEL
from utils.paper_language import DEFAULT_PAPER_LANGUAGE
from utils.paper_banana_utils import (
    retrieve_few_shot_examples,
    predict_figure_content,
    style_figure_content,
    generate_figure_visuals,
    critique_and_revise_figure,
    generate_figure_caption,
)


def process_single_figure(
    fig_plan,
    raw_materials_dir,
    model_name=TEXT_MODEL,
    image_model_name=IMAGE_MODEL,
    max_critic_rounds=1,
    paper_language=DEFAULT_PAPER_LANGUAGE,
):
    print(f"Processing figure: {fig_plan.get('figure_id', 'Unknown')}")
    title = fig_plan.get("title", "")
    plot_type = fig_plan.get("plot_type", "").lower()
    data_source_str = fig_plan.get("data_source", "").lower()
    objective = fig_plan.get("objective", "")
    aspect_ratio = fig_plan.get("aspect_ratio", "16:9")

    if plot_type not in ["plot", "diagram"]:
        task_name = "plot" if "chart" in plot_type or "plot" in plot_type else "diagram"
    else:
        task_name = plot_type

    if task_name == "plot":
        data_source_str = "experimental_log.md"
    elif data_source_str == "both":
        data_source_str = "idea.md experimental_log.md"
    # Gather raw material
    raw_content = ""
    for filename in os.listdir(raw_materials_dir):
        if not filename.endswith(".md"):
            continue

        match = False
        filename_lower = filename.lower()
        if "idea" in data_source_str and "idea" in filename_lower:
            match = True
        if "experiment" in data_source_str and "experiment" in filename_lower:
            match = True

        if match or filename_lower in data_source_str:
            filepath = os.path.join(raw_materials_dir, filename)
            raw_content += f"\n--- {filename} ---\n"
            raw_content += load_md_file(filepath)

    if task_name == "plot" and not raw_content:
        raise ValueError("Missing experiment log for statistical chart")
    if not raw_content:
        for filename in ["experimental_log.md", "idea_sparse.md"]:
            filepath = os.path.join(raw_materials_dir, filename)
            if os.path.exists(filepath):
                raw_content += f"\n--- {filename} ---\n"
                raw_content += load_md_file(filepath)

    # 1. Retrieve few-shot examples
    print(f"[{fig_plan.get('figure_id', 'Unknown')}] Retrieving few-shot examples...")
    visual_intent = f"Title: {title}\nObjective: {objective}"
    examples = retrieve_few_shot_examples(
        task_name=task_name,
        raw_content=raw_content,
        description=visual_intent,
        model_name=model_name,
    )

    # 2. Plan/Predict Content
    print(f"[{fig_plan.get('figure_id', 'Unknown')}] Planning figure content...")
    figure_desc = predict_figure_content(
        task_name=task_name,
        raw_content=raw_content,
        description=visual_intent,
        examples=examples,
        model_name=model_name,
        paper_language=paper_language,
    )

    # 3. Stylist Refinement
    print(f"[{fig_plan.get('figure_id', 'Unknown')}] Styling figure content...")
    styled_figure_desc = style_figure_content(
        task_name=task_name,
        raw_content=raw_content,
        description=visual_intent,
        figure_desc=figure_desc,
        model_name=model_name,
        paper_language=paper_language,
    )

    # 4. Initial Generation
    print(
        f"[{fig_plan.get('figure_id', 'Unknown')}] Generating initial visual with aspect ratio {aspect_ratio}..."
    )
    with write_slot(fig_plan.get("figure_id") or fig_plan, 0):
        base64_img = generate_figure_visuals(
            task_name=task_name,
            figure_description=styled_figure_desc,
            model_name=model_name,
            paper_language=paper_language,
            image_model_name=image_model_name,
            aspect_ratio=aspect_ratio,
            raw_content=raw_content,
        )

    current_description = styled_figure_desc
    current_img = base64_img

    # 5. Critic Iteration
    critic_history = []
    for round_idx in range(max_critic_rounds):
        print(
            f"[{fig_plan.get('figure_id', 'Unknown')}] Running critic round {round_idx + 1}/{max_critic_rounds}..."
        )
        try:
            revised_desc, suggestions = critique_and_revise_figure(
                task_name=task_name,
                raw_content=raw_content,
                description=visual_intent,
                figure_desc=current_description,
                base64_image=current_img,
                round_idx=round_idx,
                model_name=model_name,
                paper_language=paper_language,
            )

            critic_history.append(
                {
                    "round": round_idx,
                    "suggestions": suggestions,
                    "revised_description": revised_desc,
                }
            )

            if suggestions.strip() == "No changes needed.":
                print(
                    f"[{fig_plan.get('figure_id', 'Unknown')}] Critic round {round_idx + 1}: No changes needed. Finishing refinement."
                )
                break

            print(
                f"[{fig_plan.get('figure_id', 'Unknown')}] Critic round {round_idx + 1}: Changes needed. Re-generating based on suggestions..."
            )
            with write_slot(fig_plan.get("figure_id") or fig_plan, round_idx + 1):
                new_img = generate_figure_visuals(
                    task_name=task_name,
                    figure_description=revised_desc,
                    model_name=model_name,
                    paper_language=paper_language,
                    image_model_name=image_model_name,
                    aspect_ratio=aspect_ratio,
                    reference_image=current_img,
                    raw_content=raw_content,
                )

            if new_img:
                current_img = new_img
                current_description = revised_desc
        except GatewayError:
            # Never bury cancellation, an exceeded budget or an uncertain paid write.
            raise
        except Exception as e:
            critic_history.append({"round": round_idx, "error": str(e)})
            print(
                f"[ERROR in {fig_plan.get('figure_id', 'Unknown')} Critic Round {round_idx + 1}]: {e}"
            )
            break

    print(f"[{fig_plan.get('figure_id', 'Unknown')}] Generating caption...")
    caption = generate_figure_caption(
        task_name=task_name,
        raw_content=raw_content,
        description=visual_intent,
        figure_desc=current_description,
        base64_image=current_img,
        model_name=model_name,
        paper_language=paper_language,
    )

    clean_description = current_description
    if "Detailed Description:" in clean_description:
        clean_description = clean_description.replace(
            "Detailed Description:", ""
        ).strip()
    if "**Detailed Description:**" in clean_description:
        clean_description = clean_description.replace(
            "**Detailed Description:**", ""
        ).strip()

    print(f"[{fig_plan.get('figure_id', 'Unknown')}] Figure processing complete.")
    return {
        "figure_id": fig_plan.get("figure_id"),
        "title": title,
        "task_name": task_name,
        "description": clean_description,
        "caption": caption,
        "aspect_ratio": aspect_ratio,
        "critic_history": critic_history,
        "base64_img": current_img,
    }


class PlottingAgent:
    def __init__(
        self,
        model_name: str = TEXT_MODEL,
        image_model_name: str = IMAGE_MODEL,
        max_critic_rounds: int = 1,
        paper_language: str = DEFAULT_PAPER_LANGUAGE,
    ):
        self.model_name = model_name
        self.image_model_name = image_model_name
        self.max_critic_rounds = max_critic_rounds
        self.paper_language = paper_language

    def run(
        self,
        outline_json_path: str,
        raw_materials_dir: str,
        output_filepath: str = None,
    ):
        with open(outline_json_path, "r", encoding="utf-8") as f:
            outline_data = json.load(f)

        plotting_plan = outline_data.get("plotting_plan", [])

        names = [re.sub(r"[^a-zA-Z0-9_-]", "_", plan["figure_id"]).lower()
                 for plan in plotting_plan]
        if not all(names) or len(set(names)) != len(names):
            raise ValueError("Figure IDs must be distinct after filename normalization.")
        results = []
        if output_filepath:
            output_dir = Path(output_filepath).parent
            (output_dir / "figures").mkdir(parents=True, exist_ok=True)
        with ContextExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(process_single_figure, plan, raw_materials_dir,
                                self.model_name, self.image_model_name, self.max_critic_rounds,
                                paper_language=self.paper_language)
                for plan in plotting_plan
            ]
            try:
                for name, future in zip(names, futures):
                    result = future.result()
                    if output_filepath:
                        relative = f"figures/{name}.png"
                        (output_dir / relative).write_bytes(base64.b64decode(
                            result.pop("base64_img"), validate=True
                        ))
                        result["image_path"] = relative
                        print(f"Saved {relative}")
                    results.append(result)
            except Exception:
                for future in futures:
                    future.cancel()
                raise
        if output_filepath:
            Path(output_filepath).write_text(json.dumps(results, indent=4, ensure_ascii=False), encoding="utf-8")
        return results
