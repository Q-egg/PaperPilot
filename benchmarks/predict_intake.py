"""Generate blind predictions. Keep labels, answers, and other threads out of model requests."""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FROZEN = "ac2fd2bfdfbe5b6cfb5770a56b0396679866565d73d6a9cd0fb0c276845e3d3f"


def requests():
    raw = Path(__file__).with_name("blind_intake.json").read_bytes()
    if sha256(raw).hexdigest() != FROZEN:
        raise ValueError("The frozen benchmark has changed.")
    items = [(x["id"], x["text"]) for x in json.loads(raw)]
    if len(items) != 60 or len({i for i, _ in items}) != len(items):
        raise ValueError("The frozen benchmark has invalid IDs.")
    return items


def generate(items, output, live, workers, reuse_intents=None):
    from research_core.agents.intent_agent import Decision
    from research_core.agents.rewrite_agent import RewriteAgent
    from research_core.common.file_utils import atomic_json
    from research_core.llm.model_config import TEXT_MODEL
    from research_core.runtime.reliability import execution_scope, stats
    from research_core.services.project_service import Project
    prior = {}
    if reuse_intents:
        prior = {r["id"]: r for r in json.loads(reuse_intents.read_bytes())}
        if set(prior) != {i for i, _ in items}:
            raise ValueError("Incomplete previous intent predictions")
        if any(r["model"] != (TEXT_MODEL if live else "") for r in prior.values()):
            raise ValueError("Model mismatch")
    with TemporaryDirectory() as tmp:
        p = Project(Path(tmp))
        rows = json.loads(output.read_bytes()) if output.exists() else []
        done = {row["id"] for row in rows}
        if any(row["model"] != (TEXT_MODEL if live else "") for row in rows):
            raise ValueError("Use a different output file for a different model.")
        if len(done) != len(rows) or done - {i for i, _ in items}:
            raise ValueError("Unexpected prior prediction IDs.")

        def infer(item):
            key, text = item
            clock = perf_counter()
            if prior:
                # Reuse only the *predicted* route. No targets, evaluator notes or old rewrites.
                # Report only the incremental usage for this arm of the comparison.
                fields = ("intent", "section", "confidence", "source", "reason", "question")
                result = {k: prior[key][k] for k in fields}
                decision = Decision(**result)
                result["model"] = prior[key]["model"]
                with execution_scope(p.root, key, "local", "default", "rewrite", deadline=monotonic() + 55):
                    result.update(RewriteAgent().rewrite(text, decision, [], model=result["model"]))
                result["usage"] = stats(p.root, key, "local", "default", detailed=False)
            else:
                result = p.assistant("case-" + key).preview(text, use_model=live)
            row = {k: result[k] for k in ("intent", "section", "confidence", "question",
                                          "source", "reason", "prompt", "keywords", "model",
                                          "rewrite_source", "rewrite_reason", "usage")}
            return dict(row, id=key, elapsed_ms=round((perf_counter() - clock) * 1000, 1))

        todo = [item for item in items if item[0] not in done]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            batch_start = monotonic()
            for start in range(0, len(todo), workers):
                # The default personal quota is 60 attempts/minute. Leave space for retries.
                if live and start:
                    interval = workers * (1.15 if prior else 2.25)
                    sleep(max(0, batch_start + interval - monotonic()))
                batch_start = monotonic()
                batch = list(pool.map(infer, todo[start:start+workers]))
                if live and all(row["source"] == "rule" and row["reason"] in {
                        "authentication", "unavailable", "forbidden", "invalid_request", "budget"
                } for row in batch):
                    raise RuntimeError("Live service unavailable. Stopped before saving a failed batch.")
                rows.extend(batch)
                atomic_json(output, rows)
                print(f"saved {len(rows)}/{len(items)}", flush=True)
    print("predictions", len(rows), "attempts", sum(r["usage"]["attempts"] for r in rows),
          "retries", sum(r["usage"]["retries"] for r in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true",
                        help="Send only the 60 synthetic prompts to the configured model. Usage may be billed.")
    parser.add_argument("--workers", type=int, choices=[1, 2], default=2)
    parser.add_argument("--reuse-intents", type=Path, help="Re-evaluate only rewrites using saved routes")
    args = parser.parse_args()
    os.environ.update(LANGFUSE_TRACING_ENABLED="false", LANGSMITH_TRACING="false",
                      LANGCHAIN_TRACING_V2="false", ORCHESTRA_MODEL_MAX_OUTPUT="512")
    generate(requests(), args.output, args.live, args.workers, args.reuse_intents)
