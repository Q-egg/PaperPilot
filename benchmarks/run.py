"""Repeatable offline evaluation of the original, serial and concurrent workflows."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
import io
import math
from pathlib import Path
import statistics
import sys
import tempfile
import time

from methods import paper_writer, paper_writer_with_plotting
from orchestra.checkpoint import atomic_json, digest
from orchestra.manuscript import FIELDS, template
from orchestra.nodes import PROMPT_VERSION
from orchestra.project import Project, Settings, delivery
from orchestra.reliability import GatewayError
from .offline import CASES, DATA, MODEL, PRICES, Offline, prepare

NAMES = {"legacy": "原流程", "serial": "串行", "parallel": "并发"}
ACTIVE = {"supplied", "automatic", "wrong_reference", "wrong_number", "resume"}
SOURCE = Path(__file__).resolve().parents[1]


def assess(text, library, has_pdf):
    """Independent fixed-case oracle. A stopped draft never earns a publication score."""
    if not has_pdf:
        return {"citations": 0, "correct": 0, "evidence": 0, "quality": None, "valid": False}
    body = text.partition(r"\begin{document}")[2].partition(r"\bibliography{")[0]
    entries = library.audit({"article": body})
    gold = DATA["sources"][0]
    # A correctly keyed but unsupported sentence is a wrong citation as well.
    correct = sum(row["supported"] and row["cite_key"] == gold["id"]
                  and row["claim"].strip(".") == gold["claim"].strip(".") for row in entries)
    # Gold check is deliberately separate from the checker that wrote the paper.
    checks = {
        "sections": all(placeholder not in body for placeholder in FIELDS.values())
                    and body.count(r"\section{") >= 5 and r"\begin{abstract}" in body,
        "claim": DATA["sections"]["related"] in body,
        "number": DATA["sections"]["experiments"] in body and r"97\%" not in body,
        "figure": r"\includegraphics" in body,
        "source": bool(entries) and correct == len(entries),
    }
    return {"citations": len(entries), "correct": correct,
            "evidence": sum(bool(row.get("evidence")) and row["supported"] for row in entries),
            "quality": sum(checks.values()) / len(checks), "valid": all(checks.values()), "checks": checks}


def baseline(folder, case, provider):
    writer = paper_writer_with_plotting if CASES[case].get("auto") else paper_writer
    kwargs = {"plotting_max_critic_rounds": 0, "plotting_model_name": MODEL} if CASES[case].get("auto") else {}
    error = ""
    interrupted = False
    with redirect_stdout(io.StringIO()):
        for _ in range(2 if case == "resume" else 1):
            try:
                writer.write_single_paper(str(folder), str(template("cvpr2025")),
                    idea_filename="idea_sparse.md", writer_model_name=MODEL, reflection_model_name=MODEL,
                    research_cutoff="2025-10", paper_language="en", **kwargs)
                error = ""
                break
            except (ValueError, RuntimeError, AssertionError) as exc:
                if case == "resume" and isinstance(exc, GatewayError) and exc.code == "cancelled":
                    interrupted = True
                elif case not in ("missing", "outage"):
                    raise
                error = type(exc).__name__
    file = folder / "content_refinement_workdir/final_refined_paper.tex"
    ok = (folder / "final_paper.pdf").is_file() and not error
    total = sum(i + o for _, i, o in provider.counts)
    cost = sum(i + 2 * o for _, i, o in provider.counts) / 1_000_000
    return {"status": "completed" if ok else "failed", "error": error, "tokens": total,
            "cost": round(cost, 8), "interrupted": interrupted, "cache_hits": 0, "cache_misses": 0,
            "reused": 0, "retries": 0, "estimated": 0}, file.read_text() if ok else ""


async def execute(root, case, mode, latency, archive=None):
    base = root / "baseline"
    raw = base / "raw_materials"
    prepare(raw, case)
    settings = Settings(model=MODEL, prompt_version=PROMPT_VERSION, data_version=DATA["version"],
                        concurrency=1 if mode == "serial" else 6, per_user=1 if mode == "serial" else 6)
    app = Project(root / "state", settings=settings)
    inputs = app.from_folder(raw, language="en", online_search=True, cutoff="2025-10", critic_rounds=0)
    with Offline(case, latency).providers() as provider:
        start = time.perf_counter()
        if mode == "legacy":
            row, tex = await asyncio.to_thread(baseline, base, case, provider)
        else:
            state = await app.run(case, inputs)
            interrupted = False
            if case == "resume":
                if state["status"] != "paused" or not provider.interrupted:
                    raise AssertionError("the injected interruption did not reach the graph")
                interrupted = True
                app = Project(root / "state")
                state = await app.run(case)
            report = delivery(state)
            b = state["budget"]
            row = {**{k: b[k] for k in ("tokens", "cost", "cache_hits", "cache_misses", "retries", "estimated")},
                   "status": state["status"], "reused": b["resumed"], "interrupted": interrupted,
                   "gaps": report["gaps"], "rounds": b["rounds"], "error": state["reason"],
                   "revisions": [k for k, v in state["nodes"].items() if k.startswith("revise:")],
                   "unverified": len(report["unverified"]), "draft_saved": "draft" in report["files"]}
            tex = Path(report["files"]["tex"]).read_text() if "pdf" in report["files"] else ""
        row["seconds"] = round(time.perf_counter() - start, 5)
        row["calls"] = len(provider.counts)
        row.update(assess(tex, app.library, bool(tex)))
        row.update(case=case, mode=mode, expected=CASES[case]["expected"])
        row["passed"] = row["status"] == row["expected"] and (row["valid"] if case in ACTIVE else not tex)
        if archive and tex:
            archive.mkdir(exist_ok=True, parents=True)
            (archive / f"{case}.tex").write_text(tex)
        if mode != "legacy" and case == "automatic":
            # Same user, project, prompt, input and model. A second task exercises the warm cache.
            start = time.perf_counter()
            warm = await app.run(case + "-warm", inputs)
            row["warm"] = {**{k: warm["budget"][k] for k in ("cache_hits", "cache_misses", "tokens", "cost")},
                           "seconds": round(time.perf_counter() - start, 5), "status": warm["status"]}
            if warm["status"] != "completed" or not row["warm"]["cache_hits"]:
                raise AssertionError("warm automatic workflow failed to reuse cached artifacts")
        return row


def fraction(n, d):
    return round(n / d, 6) if d else None


def summary(rows):
    times = sorted(r["seconds"] for r in rows)
    def total(key):
        return sum(r[key] for r in rows)
    papers = [r for r in rows if r["status"] == "completed"]
    recovery = [r for r in rows if r["interrupted"]]
    warm = [r["warm"] for r in rows if r.get("warm")]
    warm_hits = sum(w["cache_hits"] for w in warm)
    return dict(cases=len(rows), paused=sum(r["status"] == "paused" for r in rows), passed=total("passed"), pdfs=len(papers), valid=total("valid"),
                drafts=sum(r["status"] == "draft" for r in rows),
                successful_rate=fraction(total("valid"), len(rows)),
                correct_handling=fraction(total("passed"), len(rows)),
                citation_accuracy=fraction(total("correct"), total("citations")),
                evidence_coverage=fraction(total("evidence"), total("citations")),
                quality=fraction(sum(r["quality"] for r in papers), len(papers)),
                elapsed_s=round(sum(times), 5), mean_s=round(statistics.mean(times), 5),
                p95_s=times[math.ceil(.95 * len(times)) - 1],
                tokens=total("tokens"), total_cost=round(total("cost"), 8),
                per_pdf_cost=round(total("cost") / len(papers), 8) if papers else None,
                recovery=fraction(sum(r["valid"] for r in recovery), len(recovery)),
                cache_hit=fraction(total("cache_hits"), total("cache_hits")+total("cache_misses")),
                warm_hit=fraction(warm_hits, warm_hits + sum(w["cache_misses"] for w in warm)),
                warm_runs=len(warm), resumed_nodes=total("reused"), estimated_calls=total("estimated"))


def compare(rows, cost_threshold):
    by_mode = {mode: [r for r in rows if r["mode"] == mode] for mode in NAMES}
    aggregate = {mode: summary(group) for mode, group in by_mode.items()}
    warnings = []
    for old, serial, concurrent in zip(*by_mode.values(), strict=True):
        if not old["case"] == serial["case"] == concurrent["case"]:
            raise ValueError("cases must be aligned")
        for r in (old, serial, concurrent):
            if r["cost"] > cost_threshold:
                warnings.append([r["mode"], r["case"], r["repeat"], "over_budget"])
            if not r["passed"]:
                warnings.append([r["mode"], r["case"], r["repeat"], "unexpected_result"])
        for r in (serial, concurrent):
            if (old["quality"] is not None and (r["quality"] or 0) < old["quality"]
                    and old["case"] in ACTIVE):
                warnings.append([r["mode"], r["case"], r["repeat"], "quality_regression"])
        if (serial["quality"], serial["status"]) != (concurrent["quality"], concurrent["status"]):
            warnings.append(["parallel", serial["case"], serial["repeat"], "different_result"])
    return aggregate, warnings


def markdown(data):
    meta = data["metadata"]
    lines = ["# PaperPilot 离线对比报告", "",
             f"固定样本 {meta['data_version']}，每组重复 {meta['repeats']} 次。外部服务由 {MODEL} 模拟，"
             f"模型和检索各次模拟等待 {meta['latency_ms']:g} ms。工作流、MCP、PDF 解析、绘图和编译在本机实际执行。", "",
             f"提示词版本 `{PROMPT_VERSION}`，原流程提示词版本 `{meta['legacy_prompt']}`，数据摘要 `{meta['data_digest']}`。", "",
             "| 流程 | 符合预期 | 生成 PDF | 五项全过 | 降级草稿 | 总耗时 s | P95 s | 模拟 Token | 折算单篇 USD |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    def pct(x):
        return f"{x:.1%}" if x is not None else "不适用"
    for mode, r in data["summary"].items():
        lines.append(f"| {NAMES[mode]} | {r['passed']}/{r['cases']} | {r['pdfs']} | {r['valid']} | {r['drafts']} | "
                     f"{r['elapsed_s']:.2f} | {r['p95_s']:.3f} | {r['tokens']} | {r['per_pdf_cost']:.6f} |")
    lines.extend(["", "| 流程 | 完整成功率 | 引用准确率 | 证据覆盖率 | 生成质量 | 恢复成功率 | 冷缓存命中率 | 热缓存命中率 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for mode, r in data["summary"].items():
        vals = [pct(r[k]) for k in ("successful_rate", "citation_accuracy", "evidence_coverage", "quality",
                                    "recovery", "cache_hit", "warm_hit")]
        lines.append("| " + NAMES[mode] + " | " + " | ".join(vals) + " |")
    lines += ["", "## 场景明细", "", "| 场景 | 预期 | 原流程 | 串行 | 并发 |", "|---|---|---|---|---|"]
    for key, case in CASES.items():
        result = []
        for mode in NAMES:
            sample = [r for r in data["runs"] if r["case"] == key and r["mode"] == mode]
            outcomes = "/".join(sorted(set(r["status"] for r in sample)))
            result.append(f"{outcomes} · {sum(r['passed'] for r in sample)}/{len(sample)}")
        lines.append("| " + " | ".join([case["description"], case["expected"], *result]) + " |")
    lines.extend(["", "## 指标口径", "",
        "- 原流程使用原来的两条写作入口、三轮反思与真实 TeX 编译。串行和并发使用相同的新图与输入，分别允许 1 和 6 个节点并发。每次冷启动使用独立目录，自动绘图场景另做同项目热缓存复测。",
        "- 时间从进入写作流程到返回状态，含恢复、编译和报告，不含材料准备及索引。P95 使用最近秩法。中断在章节写作开始时注入，原流程全量重跑，新流程重建实例后续跑。另有 SIGKILL 测试验证进程中断。",
        "- 完整成功率为通过全部五项检查的 PDF 占所有输入的比例。缺材料、无支持证据、依赖不可用时应暂停或产出草稿，均不算成功定稿。符合预期要求状态正确，且应定稿的场景须通过五项检查。",
        "- 五项检查为章节完整、金标准论点及引用匹配、实验数字正确、配图存在、引用原文支持。生成质量为有 PDF 样本的五项平均通过率，仅评价固定样本。引用准确率核对金标准键与原文，证据覆盖率统计有支持片段的引用占比，均只统计已出 PDF 的正文引用。",
        "- Token 由固定分词规则估算，每张图片计 256。虚构的模拟费率为每百万输入 1 USD、输出 2 USD。单篇成本为本组全部模拟成本除以已出 PDF 数量。故障中若调用量无法确认，网关保留预估用量。真实费用为零，耗时和费率不能外推至线上。",
        f"- 预算比较线为每任务 {meta['cost_threshold']} 模拟 USD，超过时列在下方。逐次调用量、恢复、缓存、费用和五项明细见 comparison.json。", "",
        "## 异常和回归样例", ""])
    warnings = {}
    for mode, case, run, issue in data["warnings"]:
        warnings.setdefault((mode, case, issue), []).append(str(run))
    labels = {"over_budget": "超过模拟预算", "quality_regression": "质量低于基线",
              "different_result": "串并行结果不同", "unexpected_result": "未达到场景预期"}
    lines += [f"- {NAMES[mode]} · {CASES[case]['description']} · {labels[issue]} · 第 {', '.join(runs)} 轮"
              for (mode, case, issue), runs in warnings.items()] or ["未发现异常。"]
    return "\n".join(lines) + "\n"


async def run(output, repeats=3, latency_ms=80, cost_threshold=.01):
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(repeats):
        for case in CASES:
            for mode in (NAMES if not i % 2 else reversed(NAMES)):
                with tempfile.TemporaryDirectory() as tmp:
                    row = await execute(Path(tmp), case, mode, latency_ms / 1000,
                                        output / "baseline" if not i and mode == "legacy" else None)
                    row["repeat"] = i + 1
                    rows.append(row)
                    print(i+1, mode, case, row["status"], round(row["seconds"], 3), flush=True)
    aggregate, warnings = compare(rows, cost_threshold)
    prompts = sorted((SOURCE / "methods/prompts").glob("*.py"))
    metadata = dict(model=MODEL, data_version=DATA["version"], data_digest=digest(DATA)[:16],
                    prompt_version=PROMPT_VERSION, legacy_prompt=digest([p.read_text() for p in prompts])[:16],
                    python=sys.version.split()[0], repeats=repeats, prices=PRICES, latency_ms=latency_ms,
                    cost_threshold=cost_threshold)
    data = {"metadata": metadata, "summary": aggregate, "runs": rows, "warnings": warnings}
    atomic_json(output / "comparison.json", data)
    atomic_json(output / "baseline" / "runs.json", [r for r in rows if r["mode"] == "legacy"])
    (output / "comparison.md").write_text(markdown(data), encoding="utf-8")
    if not all(r["warm"]["status"] == "completed" and r["warm"]["cache_hits"] == 9
               for r in rows if r.get("warm")):
        raise AssertionError("cacheable automatic stages were not all reused")
    return not any(mode != "legacy" and problem != "over_budget" for mode, _, _, problem in warnings)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=SOURCE / "acceptance")
    cli.add_argument("--repeats", type=int, default=3)
    cli.add_argument("--latency-ms", type=float, default=80)
    cli.add_argument("--cost-threshold", type=float, default=.01)
    args = cli.parse_args()
    if args.repeats < 1 or min(args.latency_ms, args.cost_threshold) < 0:
        cli.error("repeats must be positive, latency and threshold nonnegative")
    if not asyncio.run(run(args.output, args.repeats, args.latency_ms, args.cost_threshold)):
        raise SystemExit("Check comparison.md for regressions.")


if __name__ == "__main__":
    main()
