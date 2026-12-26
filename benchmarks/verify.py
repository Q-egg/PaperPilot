"""Run every local test and save a path-free, machine-readable acceptance record."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Records(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = []

    def startTest(self, test):
        super().startTest(test)
        self.start = time.perf_counter()
        self.prior = (len(self.failures), len(self.errors), len(self.skipped))

    def stopTest(self, test):
        counts = len(self.failures), len(self.errors), len(self.skipped)
        status = next((name for before, after, name in zip(self.prior, counts, ("failure", "error", "skipped"))
                       if after > before), "ok")
        self.rows.append({"id": test.id(), "status": status,
                          "seconds": round(time.perf_counter() - self.start, 4)})
        super().stopTest(test)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "acceptance")
    parser.add_argument("--loopback", action="store_true", help="Also use temporary 127.0.0.1 HTTP fixtures")
    args = parser.parse_args()
    # Tests set their own dummy credentials and temporarily opt in to the local collector.
    for key in ("LANGFUSE_BASE_URL", "LANGFUSE_HOST", "LANGFUSE_SECRET_KEY", "LANGFUSE_PROJECT_ID",
                "LANGFUSE_PUBLIC_KEY", "ALIYUN_API_KEY", "DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY",
                "SMTP_PASSWORD", "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"):
        os.environ[key] = ""
    os.environ.update(LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false",
                      LANGFUSE_TRACING_ENABLED="false", PO_TEST_LOOPBACK=str(int(args.loopback)),
                      ORCHESTRA_FALLBACK_MODELS_JSON="{}", ORCHESTRA_LIMITS_JSON="{}",
                      ORCHESTRA_PRICES_JSON="{}")
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    count = suite.countTestCases()
    start = time.perf_counter()
    result = unittest.TextTestRunner(verbosity=2, resultclass=Records).run(suite)
    passed = (result.wasSuccessful() and not result.skipped and not result.expectedFailures
              and count == result.testsRun == len(result.rows) and count > 0)
    summary = {"tested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "python": sys.version.split()[0], "platform": platform.system(), "loopback_http": args.loopback,
               "packages": {p: version(p) for p in ("langgraph", "mcp", "pymupdf", "streamlit", "openai",
                                                     "fastapi", "celery", "redis", "pymysql",
                                                     "chromadb-client", "onnxruntime", "tokenizers")},
               "total": result.testsRun, "seconds": round(time.perf_counter()-start, 3),
               "status": dict(Counter(row["status"] for row in result.rows)), "passed": passed,
               "tests": result.rows}
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "tests.json"
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not passed:
        raise SystemExit("Acceptance is incomplete. Check the failures or skipped cases.")


if __name__ == "__main__":
    main()
