"""Command-line client for manuscript tasks and scoped research conversations."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path

from research_core.llm.model_config import IMAGE_MODEL, TEXT_MODEL
from research_core.llm.providers.qwen_image import normalize_png
from research_core.prompts.system_prompt import PROMPT_LIMITS, PROMPT_VERSION
from research_core.runtime.reliability import dashboard, resolve_write
from research_core.services.project_service import DEFAULT_ROOT, GATES, STATUS, Project, delivery
from research_core.workflow import Settings

NOTICE = ("执行写作会把研究材料发送给已配置的模型服务，可能计费。"
          "仅开启 --online-search 才向外部学术服务发送检索词和文献标识。")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--root", type=Path, help="状态目录，默认 ORCHESTRA_ROOT 或项目下的 .orchestra")
    common.add_argument("--user", help="本机用户隔离标识，默认 ORCHESTRA_USER 或 local")
    common.add_argument("--project", help="项目隔离标识，默认 default")
    common.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
    root = Parser(prog="python -m research_core", parents=[common],
                  description="PaperPilot 科研论文写作与智能审校平台。" + NOTICE)
    commands = root.add_subparsers(dest="command", required=True, metavar="命令")

    def command(name, desc, *, task=False):
        sub = commands.add_parser(name, parents=[common], help=desc, description=desc)
        if task:
            sub.add_argument("task", help="任务 ID")
        return sub

    intake = command("assist", "识别意图并改写提示。默认会调用文本模型，仅预览，不执行。")
    intake.add_argument("thread", help="会话标识")
    intake.add_argument("text", help="本轮请求")
    intake.add_argument("--local", action="store_true", help="仅使用本地规则和模板")
    execute = command("dispatch", "确认执行最近一次预览，生成操作可能计费。" + NOTICE)
    execute.add_argument("thread")
    execute.add_argument("version", help="assist 返回的会话版本")
    execute.add_argument("--task", help="已有任务或新论文标识")
    execute.add_argument("--plan-version", type=int, help="改章必须指定待修改的计划版本")
    execute.add_argument("--log", type=Path, help="实验记录文件")
    execute.add_argument("--language", choices=["zh", "en"], default="zh")
    for sub in (intake, execute):
        sub.add_argument("--max-cost", type=float, help="操作费用上限，单位 USD。需配置模型单价")
    session = command("session", "查看或清除当前用户和项目内的短期记忆")
    session.add_argument("thread")
    session.add_argument("--clear", action="store_true", help="清除会话并作废其预览")

    start = command("run", "新建写作任务。" + NOTICE, task=True)
    start.add_argument("materials", type=Path, help="含 idea_sparse.md 和 experimental_log.md 的目录")
    start.add_argument("--language", choices=["zh", "en"], default="zh")
    start.add_argument("--template", choices=["cvpr2025", "iclr2025"], default="cvpr2025")
    start.add_argument("--model", default=TEXT_MODEL, help="文本模型标识")
    start.add_argument("--image-model", default=IMAGE_MODEL)
    start.add_argument("--no-plot", action="store_true", help="无配图时也不调用绘图，保留待补草稿")
    start.add_argument("--online-search", action="store_true", help="同时查询线上文献服务")
    start.add_argument("--cutoff", help="检索截止月 YYYY-MM")
    start.add_argument("--critic-rounds", type=int, default=1, help="单图检查次数")
    start.add_argument("--approvals", default="", help="逗号分隔的可选审批点 plan,outline,evidence,final")
    start.add_argument("--max-cost", type=float, help="任务费用上限，单位 USD。需配置模型单价")
    start.add_argument("--estimate", action="append", metavar="NODE=USD",
                       help="节点单次预估费用，可重复。用于变更预览和准入")
    start.add_argument("--expires-at", type=float, help="任务过期时间，Unix 秒")
    for flag, kind, info in (
        ("max_rounds", int, "补检和修订总轮数上限"), ("timeout", float, "任务总活跃时长，秒"),
        ("node_timeout", float, "单节点时限，秒"), ("concurrency", int, "全局节点并发"),
        ("per_user", int, "个人节点并发"), ("cache_ttl", float, "缓存有效秒数，0 关闭"),
    ):
        start.add_argument("--" + flag.replace("_", "-"), type=kind, default=getattr(Settings, flag),
                           help=f"{info}，默认 {getattr(Settings, flag)}")
    command("resume", "恢复原任务并刷新本地文献和记忆版本。" + NOTICE, task=True)
    command("tasks", "列出项目内任务")
    status = command("status", "查看状态、缺口与交付文件", task=True)
    status.add_argument("--view", choices=["plan", "outline", "search", "plot", "write", "review",
                                           "compile", "nodes", "inputs", "approvals", "events", "settings", "skills"])
    command("trace", "查看节点、依赖调用与未确认写入", task=True)
    panel = command("dashboard", "查看当前用户和项目的成功率、延迟、限流、熔断和告警")
    panel.add_argument("--window", type=int, default=3600, help="统计窗口，秒")
    preview = command("preview", "预览修改影响和预计新增费用，不提交", task=True)
    edit = command("edit", "提交材料、章节、审批或图片变更，不自动续跑", task=True)
    for sub in (start, preview, edit):
        sub.add_argument("--prompt-limit", action="append", metavar="NODE=TOKENS",
                         help="覆盖节点输入预算，可重复")
    for sub in (preview, edit):
        sub.add_argument("--patch", type=Path, help="UTF-8 JSON 变更对象文件")
        sub.add_argument("--goal", type=Path, help="研究目标文件")
        sub.add_argument("--log", type=Path, help="实验日志文件")
        sub.add_argument("--section", nargs=2, action="append", metavar=("ID", "SCOPE"),
                         help="修改单章研究范围，可重复")
        sub.add_argument("--manual", nargs=2, action="append", metavar=("ID", "FILE"),
                         help="导入并保护人工正文，可重复")
        sub.add_argument("--unprotect", action="append", metavar="ID", help="解除章节保护，可重复")
        sub.add_argument("--approve-evidence", action="append", metavar="APPROVAL_ID",
                         help="核对具体论点与原文后，绑定该条审核标识，可重复")
        images = sub.add_mutually_exclusive_group()
        images.add_argument("--figure", nargs=2, action="append", metavar=("IMAGE", "CAPTION"),
                            help="替换整套配图，每张图重复传入一次")
        images.add_argument("--clear-figures", action="store_true", help="清除自带配图，遵循原绘图设置")
    decisions = [command(name, info + "，不自动续跑", task=True)
                 for name, info in (("approve", "通过当前审批"), ("reject", "驳回任务"),
                                    ("pause", "请求暂停"), ("cancel", "终止任务"))]
    for sub in [edit, *decisions]:
        sub.add_argument("--note", default="", help="操作说明")
        sub.add_argument("--version", type=int, help="预期计划版本，过期时拒绝变更")
    resolve = command("resolve", "仅在已向供应商核对结果后处理待确认写入，不重发请求", task=True)
    resolve.add_argument("receipt", help="trace 中 pending_writes 的 receipt")
    decision = resolve.add_mutually_exclusive_group(required=True)
    decision.add_argument("--not-executed", action="store_true", help="已确认未执行，允许以后重发")
    decision.add_argument("--image", type=Path, help="已取回生成图片，导入本地回执以免重复计费")

    index = command("index", "导入本地论文 PDF，保留原文页码和版本")
    index.add_argument("pdf", type=Path)
    for arg in ("doc-id", "title", "year", "doi", "venue"):
        index.add_argument("--" + arg)
    index.add_argument("--author", action="append", help="一位作者，可重复")
    library = command("library", "列出已索引论文，或检索原文")
    library.add_argument("--query")
    library.add_argument("--limit", type=int, default=5)
    library.add_argument("--rounds", type=int, default=0)
    memory = command("memory", "管理当前项目的长期记忆")
    actions = memory.add_subparsers(dest="action", required=True)
    def action(name, desc):
        return actions.add_parser(name, parents=[common], help=desc)

    action("list", "查看记忆").add_argument("--all", action="store_true", help="包括失效项")
    action("search", "检索记忆").add_argument("query")
    invalidate = action("invalidate", "使来源版本不符的记忆失效")
    invalidate.add_argument("source")
    invalidate.add_argument("source_version")
    add = action("add", "添加记忆")
    add.add_argument("--key")
    add.add_argument("--expires-at", type=float, help="失效时间，Unix 秒")
    correct = action("correct", "修正记忆")
    delete = action("delete", "删除记忆")
    for sub in (correct, delete):
        sub.add_argument("key")
        sub.add_argument("--version", type=int, help="预期记忆版本")
    for sub in (add, correct):
        sub.add_argument("text")
        sub.add_argument("--source", required=True, help="信息来源")
        sub.add_argument("--source-version", help="来源版本")
    return root


def pairs(items, convert):
    values = {}
    for item in items or []:
        key, separator, raw = item.partition("=")
        if not key or not separator:
            raise ValueError("请使用 NODE=VALUE 格式")
        values[key] = convert(raw)
    if convert is int and (set(values) - set(PROMPT_LIMITS) or any(v <= 0 for v in values.values())):
        raise ValueError("请为 outline、plot、write、review、revise 设置正整数 Token 预算")
    return values


def configuration(args):
    return Settings(
        model=args.model, prompt_version=PROMPT_VERSION, max_rounds=args.max_rounds,
        timeout=args.timeout, node_timeout=args.node_timeout, max_cost=args.max_cost,
        concurrency=args.concurrency, per_user=args.per_user, cache_ttl=args.cache_ttl,
        approvals=tuple(gate.strip() for gate in args.approvals.split(",") if gate.strip()),
        estimates=pairs(args.estimate, float),
    )


def changes(project, args):
    state = project.status(args.task)
    patch = json.loads(args.patch.read_text(encoding="utf-8")) if args.patch else {}
    if not isinstance(patch, dict):
        raise ValueError("--patch 需要 JSON 对象")
    if args.goal:
        patch["goal"] = args.goal.read_text(encoding="utf-8").strip()
    if args.log:
        patch["experimental_log"] = args.log.read_text(encoding="utf-8").strip()
    for section, scope in args.section or []:
        patch.setdefault("sections", {})[section] = scope
    for section, path in args.manual or []:
        patch.setdefault("manual", {})[section] = Path(path).read_text(encoding="utf-8")
    for section in args.unprotect or []:
        patch.setdefault("manual", {})[section] = None
    if args.approve_evidence:
        old = state["inputs"].get("evidence_approvals", [])
        patch["evidence_approvals"] = list(dict.fromkeys(old + args.approve_evidence))
    if args.prompt_limit:
        patch["prompt_limits"] = {**state["inputs"].get("prompt_limits", {}),
                                  **patch.get("prompt_limits", {}),
                                  **pairs(args.prompt_limit, int)}
    if args.clear_figures:
        patch["figures"] = []
    if args.figure:
        patch["figures"] = [project.figure(name, Path(name).read_bytes(), caption,
                                           save=args.command == "edit")
                            for name, caption in args.figure]
    if not patch:
        raise ValueError("请提供至少一项变更")
    return patch


def memory(store, args):
    if args.action == "list":
        return {"memories": store.list(include_inactive=args.all)}
    if args.action == "search":
        return {"memories": store.search(args.query)}
    if args.action == "add":
        return store.remember(args.text, args.source, key=args.key, expires_at=args.expires_at,
                              source_version=args.source_version)
    if args.action == "correct":
        return store.correct(args.key, args.text, args.source, expected_version=args.version,
                             source_version=args.source_version)
    if args.action == "invalidate":
        return {"invalidated": store.invalidate(args.source, args.source_version)}
    if not store.delete(args.key, expected_version=args.version):
        raise ValueError("记忆不存在或版本已变化")
    return {"deleted": args.key}


def execute(args):
    cmd = args.command
    settings = configuration(args) if cmd == "run" else None
    if cmd in {"assist", "dispatch"}:
        settings = Settings(model=TEXT_MODEL, max_cost=args.max_cost)
    project = Project(getattr(args, "root", None) or os.getenv("ORCHESTRA_ROOT") or DEFAULT_ROOT,
                      getattr(args, "user", None) or os.getenv("ORCHESTRA_USER") or "local",
                      getattr(args, "project", "default"),
                      settings=settings)
    if cmd in {"assist", "dispatch", "session"}:
        assistant = project.assistant(args.thread)
        if cmd == "session":
            if args.clear:
                assistant.clear()
            revision, turns = assistant.sessions.read(args.thread)
            return {"version": revision, "turns": turns}
        if cmd == "assist":
            return assistant.preview(args.text, use_model=not args.local)
        report = asyncio.run(assistant.execute(
            args.version, task=args.task, expected_version=args.plan_version,
            log=args.log.read_text(encoding="utf-8") if args.log else "", language=args.language))
        if "task_id" in report:
            return {**report, "delivery": project.export(report)}
        return report
    if cmd == "tasks":
        return {"tasks": project.tasks()}
    if cmd == "dashboard":
        if args.window <= 0:
            raise ValueError("统计窗口必须为正数")
        return dashboard(project.root, *project.owner.values(), window_seconds=args.window)
    if cmd == "memory":
        return memory(project.memory, args)
    if cmd == "index":
        return project.library.index_pdf(args.pdf, args.doc_id, args.title, authors=args.author,
                                         year=args.year, doi=args.doi, venue=args.venue)
    if cmd == "library":
        if args.query:
            return {"hits": project.library.search(args.query, args.limit, rounds=args.rounds)}
        return {"papers": project.library.documents()}

    task = args.task
    if cmd == "run":
        if any(t["task_id"] == task for t in project.tasks()):
            raise ValueError("任务 ID 已使用。请使用 resume 续跑，或指定新 ID。")
        inputs = project.from_folder(
            args.materials, language=args.language, template_name=args.template,
            online_search=args.online_search, use_plotting=not args.no_plot, cutoff=args.cutoff,
            critic_rounds=args.critic_rounds, image_model=args.image_model,
        )
        if args.prompt_limit:
            inputs["prompt_limits"] = pairs(args.prompt_limit, int)
        if args.expires_at is not None:
            inputs["expires_at"] = args.expires_at
        state = asyncio.run(project.run(task, inputs))
    elif cmd == "resume":
        state = asyncio.run(project.run(task))
    elif cmd == "status":
        state = project.status(task)
        if args.view == "skills":
            return {"skills": {name: {"status": item["status"], "calls": item["skills"]}
                               for name, item in state["nodes"].items() if item.get("skills")}}
        if args.view:
            return {args.view: state.get(args.view, state["results"].get(args.view))}
    elif cmd == "trace":
        project.status(task)
        return project.trace(task)
    elif cmd == "preview":
        return project.preview(task, changes(project, args))
    elif cmd == "resolve":
        state = project.status(task)
        result = None
        if args.image:
            result = normalize_png(base64.b64encode(args.image.read_bytes()).decode("ascii"))
        resolve_write(project.root, task, *project.owner.values(), args.receipt,
                      not_executed=args.not_executed, result=result)
        project.export(state)
        return {"task_id": task, "receipt": args.receipt, "resolved": True}
    else:
        patch = changes(project, args) if cmd == "edit" else None
        state = project.decide(task, cmd, patch, args.note, args.version)
    report = delivery(state) if state["status"] == "running" else project.export(state)
    return {**state, "delivery": report}


def human(data, command):
    if "delivery" in data:
        report = data["delivery"]
        budget = report["budget"]
        print(f"{report['task_id']} · 计划 v{report['plan_version']} · {STATUS[report['status']]}")
        if report.get("waiting"):
            print("下一步请审核" + GATES[report["waiting"]])
        elif report["reason"]:
            print(report["reason"])
        cost = "存在未定价调用" if budget.get("unpriced") else f"USD {budget['cost']:.6f}"
        print(f"累计 {budget['elapsed']:.2f} 秒，{budget['tokens']} Token，费用 {cost}，"
              f"缓存命中 {budget['cache_hits']} 次，断点复用 {budget['resumed']} 次。")
        for gap in report["gaps"] + report["notices"]:
            print("· " + gap)
        for row in report["unverified"]:
            print(f"· 待复核 {row['section']} 第 {row['paragraph']} 段 · {row['cite_key']} · "
                  f"{row.get('approval_id') or '缺少原文'}")
        for row in report.get("pending_writes", []):
            print("· 待核对写入 " + row["receipt"])
        for name, path in report["files"].items():
            print(f"{name}  {path}")
        if report.get("report"):
            print("交付报告  " + report["report"])
    elif command == "preview":
        print(f"计划 v{data['plan_version']} · 受影响节点 " + ("、".join(data["nodes"]) or "无"))
        print(f"已知预计新增费用 USD {data['estimated_cost']:.6f}")
        if data["unpriced"]:
            print("尚未提供估价的节点 " + "、".join(data["unpriced"]))
        for path in data["artifacts"]:
            print("需更新  " + path)
    elif command == "dashboard":
        print(f"成功 {data['completed']}/{data['tasks']}，成功率 {data['success_rate']:.1%}，"
              f"P95 {data['p95_ms']:.1f} ms，降级率 {data['degradation_rate']:.1%}")
        print(f"排队 {data['queue_length']}，限流 {data['throttles']}，熔断 {data['circuits_opened']}")
        for alert in data["alerts"]:
            print("· " + alert)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    machine = "--json" in argv
    try:
        args = parser().parse_args(argv)
        # Keep third-party progress messages separate from the machine-readable reply.
        with redirect_stdout(sys.stderr):
            data = execute(args)
        if machine:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False))
        else:
            human(data, args.command)
        if args.command in {"run", "resume"} or args.command == "dispatch" and "delivery" in data:
            if data["status"] == "failed":
                return 1
            if data["status"] not in {"completed", "waiting"}:
                return 3
        return 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, sqlite3.Error) as exc:
        message = str(exc) or type(exc).__name__
        if isinstance(exc, FileNotFoundError) and (
            not exc.filename or Path(exc.filename).name == "checkpoint.json"
        ):
            message = "当前用户和项目下找不到指定任务，请检查任务 ID 或使用 tasks。"
        elif isinstance(exc, sqlite3.Error):
            message = "本地项目数据库暂不可用，请检查目录权限和剩余空间。"
        elif isinstance(exc, KeyError):
            message = "缺少所需字段或指定的记录不存在。"
        elif isinstance(exc, RuntimeError) and args.command == "index":
            message = "无法解析 PDF，请检查文件完整性、加密状态和文字层。"
        if machine:
            print(json.dumps({"error": message}, ensure_ascii=False))
        else:
            print("操作未完成  " + message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
