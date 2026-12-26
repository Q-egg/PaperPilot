"""Isolate and limit each statistics job independently."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from research_core.runtime.reliability import GatewayError, request_timeout

WORKER = Path(__file__).resolve().parents[1] / "workers" / "experiment_analysis_worker.py"


class AnalysisWorker:
    """Summarize a finite numeric series in a resource-limited process."""

    def __call__(self, ctx, request):
        return self.run(request.values, ctx.timeout)

    def __init__(self):
        self.process = None

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.kill()

    def run(self, values, timeout):
        # No code, path, inherited environment, credentials or network handles from the caller.
        with TemporaryDirectory() as empty:
            with subprocess.Popen(
                [sys.executable, "-ISB", str(WORKER)],
                cwd=empty,
                env={},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            ) as child:
                self.process = child
                try:
                    output, _ = child.communicate(
                        json.dumps(values, allow_nan=False).encode(),
                        timeout=min(timeout, request_timeout(3)),
                    )
                except subprocess.TimeoutExpired:
                    self.stop()
                    child.communicate()
                    raise GatewayError("timeout") from None
                if child.returncode:
                    raise GatewayError("invalid_response")
                return json.loads(output)
