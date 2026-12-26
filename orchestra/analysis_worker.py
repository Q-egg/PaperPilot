"""Isolated, bounded numeric summaries. Only JSON on stdin, no executable expressions."""
import json
import math
import resource
import statistics
import sys


def main():
    cap = 128 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    if sys.platform != "darwin":
        resource.setrlimit(resource.RLIMIT_DATA, (cap, cap))
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    # All imports are complete. Prevent new descriptors (including files and sockets).
    resource.setrlimit(resource.RLIMIT_NOFILE, (3, 3))
    raw = sys.stdin.buffer.read(131073)
    if len(raw) > 131072:
        raise ValueError("input limit")
    values = json.loads(raw)
    if not 1 <= len(values) <= 4096 or not all(
        type(x) in (int, float) and math.isfinite(x) and abs(x) < 1e100 for x in values
    ):
        raise ValueError("invalid series")
    result = dict(count=len(values), minimum=min(values), maximum=max(values),
                  mean=statistics.fmean(values), median=statistics.median(values),
                  stdev=statistics.pstdev(values))
    # Linux enforces the address-space and heap limits above. ru_maxrss there
    # can also include the pre-exec high-water mark of the embedding worker.
    if sys.platform == "darwin" and resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > cap:
        raise MemoryError()
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
