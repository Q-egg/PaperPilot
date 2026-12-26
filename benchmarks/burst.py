"""Run two cold four-process, sixteen-task offline batches and a cancellation probe."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

import pymupdf

from research_core.common.file_utils import atomic_json, try_lock
from research_core.common.hash_utils import checksum, digest
from research_core.config.settings import Settings
from research_core.manuscript import FIELDS
from research_core.prompts.system_prompt import PROMPT_VERSION
from research_core.runtime.runtime_store import database
from research_core.services.project_service import Project, delivery

from .offline import DATA, MODEL, PRICES, Offline, prepare

SOURCE = Path(__file__).resolve().parents[1]
PROCESSES, PER_PROCESS = 4, 4
COUNT = PROCESSES * PER_PROCESS
SLOTS = 6
CASE = "automatic"


def app(root, ttl, slots=SLOTS):
    settings = Settings(model=MODEL, prompt_version=PROMPT_VERSION, data_version=DATA["version"],
                        concurrency=slots, per_user=slots, cache_ttl=ttl)
    return Project(root / "state", settings=settings)


def inputs_for(project, source):
    return project.from_folder(source, language="en", online_search=True,
                               cutoff="2025-10", critic_rounds=0)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def resources(root):
    """Read actual gateway state and probe all workflow, slot and cache locks."""
    with database(root / "state", write=False) as db:
        running = db.execute("SELECT COUNT(*) FROM events WHERE running=1").fetchone()[0]
        queued = db.execute("SELECT COUNT(*) FROM waiting").fetchone()[0]
        uncertain = db.execute("SELECT COUNT(*) FROM writes WHERE state!='committed'").fetchone()[0]
    held = 0
    for path in (root / "state/workflow").rglob("*.lock"):
        handle = try_lock(path)
        if handle is None:
            held += 1
        else:
            handle.close()
    return {"active_attempts": running, "waiting": queued, "pending_writes": uncertain,
            "held_file_locks": held}


def worker(root, worker_id):
    options = json.loads((root / "options.json").read_bytes())
    project = app(root, options["ttl"])

    async def task(index):
        key = f"paper-{worker_id}-{index}"
        start = time.perf_counter()
        state = await project.run(key, options["inputs"])
        end = time.perf_counter()
        require(state["status"] == "completed", f"{key} {state['status']} {state['reason']}")
        return {"task": key, "start": start, "end": end, "worker": worker_id}

    async def batch():
        (root / f"ready-{worker_id}").touch()
        deadline = time.monotonic() + 90
        while not (root / "start").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("worker start barrier")
            await asyncio.sleep(.005)
        return await asyncio.gather(*(task(i) for i in range(PER_PROCESS)))

    with Offline(CASE, options["latency"]).providers() as provider:
        tasks = asyncio.run(batch())
    atomic_json(root / f"finished-{worker_id}.json", {
        "tasks": tasks, "calls": provider.counts, "blocked_network": len(provider.errors),
    })


def launch(root):
    """Use independent interpreters. No in-memory semaphore or cache is shared."""
    env = {**os.environ, "ALIYUN_API_KEY": "fixture", "LANGFUSE_SECRET_KEY": "",
           "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}
    jobs = []
    with ExitStack() as files:
        try:
            for i in range(PROCESSES):
                out = files.enter_context((root / f"worker-{i}.log").open("w"))
                jobs.append(subprocess.Popen(
                    [sys.executable, "-m", "benchmarks.burst", "--worker", str(root), str(i)],
                    cwd=SOURCE, env=env, stdout=out, stderr=subprocess.STDOUT,
                ))
            deadline = time.monotonic() + 90
            while len(list(root.glob("ready-*"))) != PROCESSES:
                if time.monotonic() >= deadline or any(job.poll() is not None for job in jobs):
                    raise RuntimeError("worker startup failed")
                time.sleep(.02)
            (root / "start").touch()
            deadline = time.monotonic() + 240
            for job in jobs:
                if job.wait(timeout=max(0, deadline - time.monotonic())):
                    raise RuntimeError("worker failed")
        except Exception:
            for path in sorted(root.glob("worker-*.log")):
                print(path.name, path.read_text(errors="replace")[-2000:], file=sys.stderr)
            raise
        finally:
            for job in jobs:
                if job.poll() is None:
                    job.kill()
                job.wait(timeout=5)
    return [json.loads((root / f"finished-{i}.json").read_bytes()) for i in range(PROCESSES)]


def verify(project, task):
    from .run import assess

    state = project.status(task)
    report = delivery(state)
    require(state["status"] == "completed" and not report["gaps"] and not report["unverified"],
            f"{task} did not produce a verified final document")
    files = report["files"]
    text = Path(files["tex"]).read_text()
    with pymupdf.open(files["pdf"]) as pdf:
        rendered = "".join(page.get_text() for page in pdf)
        require(len(pdf) > 0 and "91%" in rendered, f"{task} lacks the verified PDF result")
    result = assess(text, project.library, True)
    require(result["valid"] and len(state["results"]["write"]) == len(FIELDS),
            f"{task} failed gold checks")
    require(report["audit"] and all(row["supported"] and row["evidence"]["page"] == 2
                                    for row in report["audit"]), f"{task} missing page attribution")
    figures = state["results"]["plot"]["figures"]
    require(len(figures) == 1 and Path(figures[0]["path"]).read_bytes().startswith(b"\x89PNG"),
            f"{task} no generated plot")
    trace = project.trace(task)
    attempts = [e for e in trace["events"] if e["event"] == "attempt"]
    require(all(e["status"] == "ok" for e in attempts), f"{task} contains failed attempts")
    tools = Counter(e["operation"] for e in attempts if e["kind"] == "tool")
    budget = state["budget"]
    return {
        "model_calls": sum(e["kind"] == "model" for e in attempts), "mcp": dict(tools),
        "tokens": budget["tokens"], "simulated_usd": budget["cost"],
        "hits": budget["cache_hits"], "misses": budget["cache_misses"],
        "tex_sha256": checksum(Path(files["tex"])), "plot_sha256": checksum(Path(figures[0]["path"])),
        "gold": result["checks"], "evidence_page": 2, "pdf_verified": True,
    }


def measure(root, source, ttl, latency):
    root.mkdir()
    project = app(root, ttl)
    inputs = inputs_for(project, source)
    project.trace("initialize")
    atomic_json(root / "options.json", {"inputs": inputs, "ttl": ttl, "latency": latency})
    completed = launch(root)
    observed = [row for child in completed for row in child["tasks"]]
    calls = [row for child in completed for row in child["calls"]]
    require(len(observed) == COUNT and not any(c["blocked_network"] for c in completed),
            "incomplete batch or unexpected network call")
    require(len(list((root / "state").rglob("main.pdf"))) == COUNT, "PDF outputs were shared")
    start = min(row["start"] for row in observed)
    span = max(row["end"] for row in observed) - start
    require(max(r["start"] for r in observed) < min(r["end"] for r in observed),
            "one or more tasks completed before all sixteen started")
    rows, mcp = [], Counter()
    for row in observed:
        details = verify(project, row["task"])
        mcp.update(details["mcp"])
        rows.append({"task": row["task"], "worker": row["worker"],
                     "start_s": round(row["start"] - start, 6),
                     "elapsed_s": round(row["end"] - row["start"], 6), **details})
    costs = sum(row["simulated_usd"] for row in rows)
    tokens = sum(row["tokens"] for row in rows)
    hits, misses = sum(r["hits"] for r in rows), sum(r["misses"] for r in rows)
    by_node = Counter(op for op, _, _ in calls)
    reps = 1 if ttl else COUNT
    require(by_node == {"outline": reps, "write": reps * len(FIELDS), "plot": reps, "review": COUNT},
            f"unexpected simulated model calls {by_node}")
    require(mcp == {"search_knowledge_base": reps, "search_papers": reps, "analyze_experiment": reps, "query_database": COUNT},
            f"unexpected MCP calls {mcp}")
    require(sum(r["model_calls"] for r in rows) == len(calls), "provider/trace call mismatch")
    require(tokens == sum(i + o for _, i, o in calls), "provider/trace token mismatch")
    rates = PRICES[MODEL]
    expected = sum(rates["input"] * i + rates["output"] * o for _, i, o in calls) / 1e6
    require(math.isclose(costs, expected), "provider/trace cost mismatch")
    expected_misses = 3 + len(FIELDS)
    require((hits, misses) == (((COUNT - 1) * expected_misses, expected_misses) if ttl else (0, 0)),
            f"unexpected cache statistics {hits}/{misses}")
    usage = resources(root)
    require(not any(usage.values()), f"leaked resources {usage}")
    times = sorted(r["elapsed_s"] for r in rows)
    return {
        "finished": len(rows), "verified": sum(r["pdf_verified"] for r in rows),
        "wall_s": round(span, 6), "throughput_papers_s": round(COUNT / span, 6),
        "p50_s": round(statistics.median(times), 6), "p95_s": times[math.ceil(.95 * COUNT) - 1],
        "model_calls": len(calls), "model_by_node": dict(by_node), "mcp": dict(mcp),
        "eligible_node_requests": COUNT * expected_misses, "cache_ttl_s": ttl,
        "cache_hits": hits, "cache_misses": misses,
        "hit_rate": round(hits / (hits + misses), 6) if ttl else None,
        "tokens": tokens, "simulated_usd": round(costs, 8), "per_paper_usd": round(costs / COUNT, 8),
        "resources_after_batch": usage, "tasks": rows,
    }


async def cancellation(root, source, latency):
    """Cancel one in-flight mock model and one queued request in a separate state directory."""
    project = app(root, ttl=0, slots=2)
    inputs = inputs_for(project, source)
    project.trace("initialize")
    with Offline(CASE, .6).providers() as provider:
        limits = json.loads(os.environ["ORCHESTRA_LIMITS_JSON"])
        limits["model"].update(concurrency=1, user_concurrency=1)
        os.environ["ORCHESTRA_LIMITS_JSON"] = json.dumps(limits)
        ids = ("cancel-running", "cancel-queued")
        jobs = [asyncio.create_task(project.run(task, inputs)) for task in ids]
        deadline = time.monotonic() + 10
        while True:
            await asyncio.sleep(.01)
            before = resources(root)
            if before["active_attempts"] == 1 and before["waiting"] == 1:
                break
            require(time.monotonic() < deadline and not any(j.done() for j in jobs),
                    f"could not establish active and queued requests {before}")
        start = time.perf_counter()
        for task in ids:
            project.decide(task, "cancel")
        ended = await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        stopped = time.perf_counter() - start
        require(all(s["status"] == "cancelled" and not s["results"] for s in ended),
                "a cancelled graph published data")
        deadline = time.monotonic() + 5
        while True:
            after = resources(root)
            if not any(after.values()):
                break
            require(time.monotonic() < deadline, f"lost slots after cancellation {after}")
            await asyncio.sleep(.02)
        reclaimed = time.perf_counter() - start
        provider.latency = latency
        result = await project.run("next", inputs)
        require(result["status"] == "completed" and verify(project, "next")["pdf_verified"],
                "follow-up could not complete")
        require(all(not project.status(task)["results"] for task in ids), "late results published")
        final = resources(root)
        require(not any(final.values()), f"lost slots after follow-up {final}")
        return {"cancelled": len(ended), "initial": before, "after": after, "after_followup": final,
                "stop_s": round(stopped, 6), "reclaim_s": round(reclaimed, 6),
                "late_results": 0, "followup_pdf_verified": True}


def markdown(data):
    meta = data["metadata"]
    a, b = data["disabled"], data["shared"]
    saved, cancel = data["reduction"], data["cancellation"]
    lines = [
        "# PaperPilot 同输入并发验收", "",
        f"每组在同一台机器上启动 {PROCESSES} 个独立 Python 进程，每进程提交 {PER_PROCESS} 个任务。"
        f"首份任务完成前，全部 {COUNT} 个任务均已启动。"
        f"两组各生成并核验 {COUNT} 份六章论文，每组共用项目和材料，任务 ID 各不相同。"
        f"启用缓存后，模拟模型调用从 {a['model_calls']} 次降至 {b['model_calls']} 次，减少 {saved['model_calls']:.1%}。", "",
        "| 指标 | 不使用缓存 | 共享缓存并合并相同请求 |", "| --- | ---: | ---: |",
    ]
    for title, key in (("核验通过的 PDF", "verified"), ("模拟模型调用次数", "model_calls"),
                       ("模拟 Token 数", "tokens"), ("模拟费用合计 USD", "simulated_usd"),
                       ("模拟单篇费用 USD", "per_paper_usd"), ("整批实测用时 s", "wall_s"),
                       ("单任务 P50 s", "p50_s"), ("单任务 P95 s", "p95_s"),
                       ("平均每秒交付论文数", "throughput_papers_s")):
        lines.append(f"| {title} | {a[key]} | {b[key]} |")
    lines += [
        "", f"共享组 {b['eligible_node_requests']} 次可缓存节点请求中命中 {b['cache_hits']} 次，"
        f"命中率 {b['hit_rate']:.2%}。模拟 Token 数下降 {saved['tokens']:.1%}，"
        f"按固定模拟单价折算的费用下降 {saved['simulated_usd']:.1%}。", "",
        "## 实际执行次数", "", "| 操作 | 不使用缓存 | 共享缓存 |", "| --- | ---: | ---: |",
    ]
    for category, labels in (
        ("model_by_node", {"outline": "模型生成大纲", "plot": "模型提取图表数据",
                           "write": "模型撰写章节", "review": "模型独立审稿"}),
        ("mcp", {"search_knowledge_base": "MCP 本地检索", "search_papers": "MCP 外部检索", "analyze_experiment": "MCP 实验分析",
                 "query_database": "MCP 只读查证"}),
    ):
        for key, label in labels.items():
            lines.append(f"| {label} | {a[category][key]} | {b[category][key]} |")
    lines += [
        "", "## 取消和资源回收", "",
        f"另设两个任务，模拟模型延迟 600 毫秒，在一个调用执行、另一个排队时取消。"
        f"两个工作流约 {cancel['stop_s']:.3f} 秒后返回取消状态。"
        f"取消后约 {cancel['reclaim_s']:.3f} 秒，已发出的模拟调用结束，实测在途调用、排队请求、"
        "未确认写入和仍被持有的文件锁均为 0。取消后的迟到结果没有写入任务状态。"
        "随后在相同目录和额度下重新提交一篇论文，PDF 核验通过。该组不计入上表。", "",
        "## 复验方法与边界", "",
        f"- 在项目目录运行 `python -m benchmarks.burst --latency-ms {meta['latency_ms']:g}`。"
        f"每组均从独立空缓存开始，节点并发上限为 {SLOTS}，项目使用 {meta['data_version']} 的自动绘图样例。"
        f"模型标识 `{MODEL}`，提示词版本 `{PROMPT_VERSION}`，材料摘要 `{meta['data_digest']}`。",
        "- 使用真实 LangGraph、MCP、本地 PDF 索引、Matplotlib、pdfLaTeX 与 BibTeX。"
        "每份论文独立审稿、查证、编译并读取 PDF。核对六章完整性、预设论点、91% 实验结果、图表与引文，"
        "确认支持片段位于原文第 2 页。两组的正文和图文件内容摘要完全一致。",
        f"- 测量从第一份任务启动到最后一份返回状态，含排队、生成、编译和导出报告。"
        f"不含解释器启动、材料索引和验收读回。P95 以最近秩法计算，{COUNT} 个样本下对应本组最大观察值。"
        "每组运行一次，实测速度受本机负载影响。",
        f"- 两组主测试使用隔离网络的模拟模型和检索服务，每次模拟等待 {meta['latency_ms']:g} 毫秒。"
        f"Token 按固定分词规则估算，模拟单价为每百万输入 {PRICES[MODEL]['input']} USD、"
        f"输出 {PRICES[MODEL]['output']} USD。逐次汇总与网关记录一致，未产生真实 API 费用。"
        "数据只描述本机同输入突发负载，不能外推至不同研究任务或线上服务。",
        "- 逐任务用时、命中、原文核验、用量与资源计数见 [burst.json](burst.json)。", "",
    ]
    return "\n".join(lines)


def run(output, latency_ms):
    with tempfile.TemporaryDirectory(prefix="paperpilot-burst-") as temp:
        folder = Path(temp)
        source = folder / "materials"
        prepare(source, CASE)
        latency = latency_ms / 1000
        disabled = measure(folder / "disabled", source, 0, latency)
        shared = measure(folder / "shared", source, 86400, latency)
        for item in ("tex_sha256", "plot_sha256"):
            require(len({r[item] for r in disabled["tasks"] + shared["tasks"]}) == 1,
                    f"unexpected content difference in {item}")
        cancel = asyncio.run(cancellation(folder / "cancel", source, latency))
    meta = {"processes": PROCESSES, "tasks_per_process": PER_PROCESS, "sections": len(FIELDS),
            "node_concurrency": SLOTS, "model": MODEL, "prices": PRICES, "latency_ms": latency_ms,
            "data_version": DATA["version"], "data_digest": digest(DATA)[:16],
            "prompt_version": PROMPT_VERSION, "external_services": "offline",
            "python": sys.version.split()[0], "platform": sys.platform, "architecture": os.uname().machine}
    metrics = ("model_calls", "tokens", "simulated_usd", "wall_s", "p95_s")
    reduction = {key: round(1 - shared[key] / disabled[key], 6) for key in metrics}
    data = {"metadata": meta, "disabled": disabled, "shared": shared, "reduction": reduction,
            "cancellation": cancel}
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / "burst.json", data)
    (output / "burst.md").write_text(markdown(data), encoding="utf-8")
    print(json.dumps({"reduction": reduction, "cancellation": cancel}, indent=2))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=SOURCE / "acceptance")
    cli.add_argument("--latency-ms", type=float, default=80)
    cli.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), int(args.worker[1]))
    elif not math.isfinite(args.latency_ms) or args.latency_ms < 0:
        cli.error("latency must be nonnegative")
    else:
        run(args.output, args.latency_ms)


if __name__ == "__main__":
    main()
