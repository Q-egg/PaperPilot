"""Pass only the synthetic-test identity to an isolated loopback scorer."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluator", choices=["retrieval", "contracts", "load", "holdout"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from dotenv import dotenv_values
    conf = dotenv_values(ROOT/".paper.env", interpolate=False)
    port = int(conf["PAPER_HTTP_PORT"])
    token = json.loads(conf["PAPER_EXTRA_USERS"])["verification"]
    path = args.output.resolve()
    path.parent.mkdir(exist_ok=True, parents=True)
    env = {"PAPER_API_TOKEN": token, "PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, "-B", str(ROOT/"benchmarks"/"service_eval"/(args.evaluator+".py")),
                    "--base-url", f"http://127.0.0.1:{port}", "--project", args.project,
                    "--output", str(path)], check=True, env=env, cwd=ROOT)


if __name__ == "__main__":
    main()
