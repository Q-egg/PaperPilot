"""Run independent evaluation workers. Defaults to offline generation and frozen replay."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "fixtures" / "replay"


def worker(script, *arguments, live=False):
    # Give each scorer its own work area, no app state and no previously accumulated messages.
    with TemporaryDirectory(prefix="eval-worker-") as folder:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT") if k in os.environ}
        env.update(HOME=folder, MPLCONFIGDIR=folder, XDG_CACHE_HOME=folder, ORCHESTRA_ROOT=folder,
                   LANGFUSE_TRACING_ENABLED="false", LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false")
        if live:
            env.update({k: v for k, v in os.environ.items() if k in {
                "ALIYUN_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL",
                "DEEPSEEK_BASE_URL", "ORCHESTRA_LIMITS_JSON", "ORCHESTRA_PRICES_JSON"}})
        else:
            for name in ("ALIYUN_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY", "LANGFUSE_SECRET_KEY",
                         "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"):
                env[name] = ""
        subprocess.run([sys.executable, "-IB", str(HERE / (script + ".py")), *map(str, arguments)],
                       check=True, cwd=folder, env=env, timeout=7200 if live else 300)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New report directory")
    parser.add_argument("--live", action="store_true", help="Use configured model for 60 synthetic requests")
    parser.add_argument("--judge", action="store_true", help="Also pay to judge new rewrites independently")
    args = parser.parse_args()
    if args.judge and not args.live:
        parser.error("--judge requires --live")
    out = args.output.resolve()
    if out.exists() and any(out.iterdir()):
        parser.error("Use an empty output directory so runs remain separate.")
    out.mkdir(parents=True, exist_ok=True)

    def intake():
        predictions = out / "predictions.json"
        flags = ["--live", "--workers", "1"] if args.live else []
        worker("predict_intake", "--output", predictions, *flags, live=args.live)
        worker("score_intake", "--predictions", predictions, "--output", out / "intake.json")
        if args.judge:
            worker("judge_rewrites", "--predictions", predictions, "--live",
                   "--output", out / "review.json", live=True)

    with ThreadPoolExecutor(3) as workers:
        jobs = [workers.submit(intake)]
        for module, report in (("memory_eval", "memory.json"), ("rag_eval", "rag.json")):
            jobs.append(workers.submit(worker, module, "--output", out / report))
        for job in jobs:
            job.result()
    if not args.live:
        for name in ("intake_rules", "intake_mixed", "intake_live", "rewrite_v2"):
            worker("score_intake", "--predictions", ARCHIVE / (name+".json"),
                   "--output", out / ("replay_"+name+".json"))
        worker("judge_rewrites", "--predictions", ARCHIVE / "intake_live.json", ARCHIVE / "rewrite_v2.json",
               "--review", ARCHIVE / "blind_review.json", "--output", out / "replay_review.json")
    def read(name):
        return json.loads((out / name).read_bytes())
    scores = read("intake.json")
    summary = dict(mode="live" if args.live else "local rules + separate archived replay",
                   intent=scores["intent"]["accuracy"], rewrite=scores["rewrite"]["all_non_clarify"],
                   memory=read("memory.json")["summary"]["compression"]["budget_compliant"],
                   retrieval=read("rag.json")["rounds"]["1"]["summary"])
    if not args.live:
        summary["archived_review"] = read("replay_review.json")["summary"]
    elif args.judge:
        summary["new_review"] = read("review.json")["summary"]
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
