"""Local PaperPilot workspace. Workers never touch Streamlit session state."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sqlite3
import sys
import time
from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread
from uuid import uuid4

import streamlit as st

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from research_core.common.file_utils import try_lock
from research_core.common.hash_utils import digest
from research_core.llm.model_config import configuration_errors
from research_core.llm.providers.qwen_image import normalize_png
from research_core.manuscript import validate_fragment
from research_core.prompts.system_prompt import PROMPT_LIMITS
from research_core.runtime.reliability import GatewayError, dashboard, resolve_write
from research_core.services.project_service import (
    DEFAULT_ROOT,
    GATES,
    LABELS,
    STATUS,
    Project,
    delivery,
    report_text,
)
from research_core.workflow.checkpoint import Checkpoint

_PAGES = ("新建任务", "任务与审批", "文献与记忆", "运行看板", "科研助手")
_NAMES = {"outline": "大纲", "plot": "绘图", "search": "检索", "write": "写作", "review": "核查",
          "supplement": "补检", "revise": "修订", "compile": "编译", "human": "人工处理"}
_STATES = {**STATUS, "completed": "完成", "cached": "缓存命中", "skipped": "跳过",
           "manual": "手工保留", "degraded": "降级", "interrupted": "中断", "pending": "待执行"}
_DOWNLOADS = {"pdf": ("定稿 PDF", "application/pdf"), "archive": ("源文件包", "application/zip"),
              "tex": ("LaTeX 源码", "text/plain"), "draft": ("草稿", "text/plain"),
              "bib": ("BibTeX", "text/plain"), "log": ("编译日志", "text/plain")}
_ACTIONS = {"approve": "批准", "pause": "暂停", "edit": "修改", "reject": "驳回", "cancel": "取消"}
_REASONS = {"text_match": "原文整句一致", "numeric_conflict": "数值不一致", "polarity_conflict": "语义方向待查",
            "unregistered_key": "引用键未登记", "metadata_only": "只有文献元数据", "review_required": "需人工核对",
            "no_matching_passage": "未匹配到相同表述", "missing_document": "缺少原文",
            "stale_version": "原文已更新", "stale_evidence": "片段版本失效", "manual_approval": "人工核准"}
_EXAMPLES = Path(__file__).with_name("examples")


def _title(k):
    return LABELS.get(k, k)


def _node(k):
    return " · ".join(_NAMES.get(part, _title(part)) for part in k.split(":"))


def _when(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M:%S")


def _notice(prefix, message):
    st.session_state[prefix + "message"] = message
    st.rerun()


def _check_id(value):
    if not re.fullmatch(r"[\w-][\w.-]{0,99}", value):
        raise ValueError("标识请使用 1 至 100 位中文、字母、数字、下划线或连字符。")
    return value


def _confirm(project, prefix, *, online, drawing, model=None):
    st.caption(f"模型 {model or project.settings.model} 将接收研究材料、项目记忆和引用片段，调用可能产生费用。"
               + ("自动绘图可能调用生图服务。" if drawing else "")
               + ("检索关键词、候选题名与标识符会发往公开学术平台。" if online else "文献仅在本地检索。"))
    problems = configuration_errors(drawing)
    for problem in problems:
        st.warning(problem)
    return st.checkbox("我已确认材料可发送，并同意本次可能产生的费用",
                       key=prefix + "consent", disabled=bool(problems)) and not problems


def _start(project, task, inputs, prefix):
    """Wait only for quick local gates. Active workers publish progress to disk."""
    jobs = st.session_state.setdefault(prefix + "jobs", {})
    if task in jobs and not jobs[task].done():
        raise ValueError("任务已在执行。")
    future = Future()
    jobs[task] = future

    def work():
        try:
            asyncio.run(project.run(task, inputs))
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(None)

    worker = Thread(target=work, name="paperpilot-worker", daemon=True)
    worker.start()
    worker.join(.35)
    st.session_state[prefix + "open"] = task
    st.rerun()


def _index_pdf(project, upload, doc_id, *, title=None, authors=None, year=None, doi=None):
    if not doc_id.strip():
        raise ValueError("文献标识不能为空。")
    data = upload.getvalue()
    if not data.startswith(b"%PDF-"):
        raise ValueError("请选择包含可提取文字的 PDF。")
    # Never concatenate a client-supplied filename to a local path.
    with NamedTemporaryFile(suffix=".pdf") as stream:
        stream.write(data)
        stream.flush()
        try:
            return project.library.index_pdf(stream.name, doc_id=doc_id, title=title,
                                             authors=authors, year=year, doi=doi)
        except (ValueError, RuntimeError, OSError) as exc:
            raise ValueError("文献无法解析，请检查 PDF 是否加密、缺少文字层或元数据格式不正确。") from exc


def _uploads(prefix):
    files = st.file_uploader("上传配图", type=["png", "jpg", "jpeg", "pdf"],
                             accept_multiple_files=True, key=prefix + "images")
    result = []
    for i, file in enumerate(files):
        caption = st.text_input(f"配图 {i+1} 的图注", key=f"{prefix}caption_{i}_{file.file_id}")
        result.append((file.name, file.getvalue(), caption))
    return result


def _new(project, prefix):
    st.header("新建写作任务")
    materials, references = st.columns([1.25, 1], gap="large")
    key = prefix + "new_"
    goal_from_assistant = st.session_state.pop(prefix + "proposal", None)
    if goal_from_assistant:
        st.session_state[key + "goal"] = goal_from_assistant
    with materials:
        st.subheader("研究材料")
        if st.button("载入 CVPR 示例", key=key + "sample"):
            data = json.loads((_EXAMPLES / "cvpr_example_zh.json").read_text(encoding="utf-8"))
            st.session_state[key + "goal"] = data["idea"]
            st.session_state[key + "log"] = data["log"]
            st.session_state[key + "example_caption"] = data["figure_caption"]
            st.session_state[key + "use_example"] = True
        st.caption("加载示例会替换下方研究思路、实验记录，并提供一张示例配图。")
        with st.expander("从 Markdown 或纯文本导入"):
            texts = [st.file_uploader(label, type=["md", "txt"], key=key + field + "_upload")
                     for field, label in (("goal", "导入研究思路"), ("log", "导入实验记录"))]
            if st.button("填入下方输入框", key=key + "fill", disabled=not any(texts)):
                for field, file in zip(("goal", "log"), texts):
                    if file:
                        st.session_state[key + field] = file.getvalue().decode("utf-8-sig")
        goal = st.text_area("研究思路", key=key + "goal", height=155, placeholder="研究问题、方法与预期贡献")
        log = st.text_area("实验记录", key=key + "log", height=190, placeholder="实验设置、数据、指标及原始结果")
        constraints = st.text_area("写作约束（选填）", key=key + "constraints", height=75)
    with references:
        st.subheader("文献与图表")
        docs = project.library.documents()
        st.caption(f"当前项目已有 {len(docs)} 篇本地原文。可在「文献与记忆」管理元数据或替换已有版本。")
        papers = st.file_uploader("添加参考论文", type=["pdf"], accept_multiple_files=True, key=key + "pdfs")
        images = _uploads(key)
        if st.session_state.get(key + "example_caption") and st.checkbox("复用示例配图", key=key + "use_example"):
            image = _EXAMPLES / "cvpr_example_figure.png"
            images.append((image.name, image.read_bytes(), st.session_state[key + "example_caption"]))
        drawing = st.checkbox("缺少配图时自动绘图", value=True, disabled=bool(images), key=key + "plot")
        if images:
            st.caption("本次将直接复用配图，跳过自动绘图。")
        online = st.checkbox("允许向公开学术平台检索", key=key + "online")
        if papers or images:
            st.caption("创建任务时将把所选文献的文字索引和配图保存在当前本地项目。")
    st.subheader("计划与审批")
    first, second = st.columns(2)
    language = first.radio("论文语言", ["zh", "en"], horizontal=True,
                           format_func={"zh": "中文", "en": "英文"}.get, key=key + "language")
    template = second.selectbox("论文模板", ["cvpr2025", "iclr2025"],
                                format_func={"cvpr2025": "CVPR 2025", "iclr2025": "ICLR 2025"}.get,
                                key=key + "template")
    gates = st.multiselect("人工审批点", list(GATES), default=["plan"],
                           format_func=GATES.get, key=key + "gates")
    with st.expander("任务标识、预算和并发"):
        task = st.text_input("任务标识（留空自动生成）", max_chars=100, key=key + "id").strip()
        rounds = st.number_input("最多补检与修订轮数", min_value=0, value=project.settings.max_rounds,
                                 key=key + "rounds")
        timeout = st.number_input("任务运行时限（秒）", min_value=1, value=int(project.settings.timeout),
                                  key=key + "timeout")
        concurrency = st.number_input("并发上限", min_value=1, value=project.settings.concurrency,
                                      key=key + "concurrency")
        per_user = st.number_input("单个用户并发上限", min_value=1, value=project.settings.per_user,
                                   key=key + "per_user")
        enabled = st.checkbox("限制模型费用", key=key + "limit")
        amount = st.number_input("费用上限（美元）", min_value=0., step=.1, format="%.4f",
                                 disabled=not enabled, key=key + "amount")
        st.caption("启用上限前请在服务端配置模型单价。未配置单价时，系统无法保证费用预算，会暂停相关调用。")
        estimates = {}
        if st.checkbox("提供变更预览所用的节点估价", key=key + "estimate"):
            st.caption("以美元填写单次预计费用，留空代表未知。估价仅用于预览，不影响实际计费。")
            cells = st.columns(4)
            for i, node in enumerate(name for name in _NAMES if name != "human"):
                value = cells[i % 4].number_input(_node(node) + "估价", min_value=0., value=None,
                                                 step=.01, format="%.4f", key=key + "price_" + node)
                if value is not None:
                    estimates[node] = value
    gated = "plan" in gates
    if gated:
        st.info("先保存计划，等待人工审批。创建时不会调用模型或在线检索。")
    material = digest([goal, log, constraints, online, drawing, language, template,
                       [file.file_id for file in papers],
                       [(sha256(data).hexdigest(), caption) for _, data, caption in images]])
    allowed = gated or _confirm(project, key + material, online=online, drawing=drawing and not images)
    if not st.button("创建并等待审批" if gated else "创建并执行", type="primary",
                     disabled=not allowed, key=key + "start"):
        return
    if not goal.strip() or not log.strip():
        st.warning("请先填写研究思路和实验记录。")
        return
    task = _check_id(task or f"paper-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:6]}")
    if task in {row["task_id"] for row in project.tasks()}:
        st.warning("此任务已存在，请前往「任务与审批」续跑，或更换任务标识。")
        return
    ids = [Path(file.name).stem for file in papers]
    if len(ids) != len(set(ids)) or set(ids) & {doc["doc_id"] for doc in docs}:
        st.warning("存在同名文献。请移除重复项，或在「文献与记忆」中明确替换。")
        return
    settings = replace(project.settings, approvals=tuple(gates), max_rounds=rounds, timeout=timeout,
                       max_cost=amount if enabled else None, concurrency=concurrency,
                       per_user=per_user, estimates=estimates)
    project = Project(project.root, **project.owner, settings=settings)
    figures = [project.figure(*row) for row in images]
    for doc_id, file in zip(ids, papers):
        _index_pdf(project, file, doc_id)
    inputs = project.inputs(goal, log, language=language, template_name=template,
                            figures=figures, online_search=online, use_plotting=drawing)
    inputs["constraints"] = [line.strip() for line in constraints.splitlines() if line.strip()]
    _start(project, task, inputs, prefix)


def _library(project, key):
    documents = project.library.documents()
    st.subheader(f"本地论文库 · {len(documents)} 篇")
    st.caption("导入文字版 PDF 后，可定位章节、页码与片段。原文索引仅保存在当前项目。")
    file = st.file_uploader("导入论文 PDF", type="pdf", key=key + "upload")
    if file:
        doc_id = st.text_input("文献标识", value=Path(file.name).stem, key=key + "id_" + file.file_id).strip()
        title = st.text_input("论文题名（留空读取元数据）", key=key + "title")
        authors = st.text_input("作者（可选，用分号分隔）", key=key + "authors")
        year = st.text_input("发表年份（可选）", max_chars=4, key=key + "year")
        doi = st.text_input("DOI（可选）", key=key + "doi")
        replace_old = doc_id in {row["doc_id"] for row in documents}
        if replace_old:
            st.warning("文献标识已存在。替换原文后，旧片段的审批将失效。")
        confirmed = not replace_old or st.checkbox(
            "确认替换已有原文版本", key=f"{key}confirm_{digest([file.file_id, doc_id])}")
        if st.button("导入本地论文库", type="primary", disabled=not confirmed, key=key + "index"):
            _index_pdf(project, file, doc_id, title=title.strip() or None, authors=authors.strip() or None,
                       year=year.strip() or None, doi=doi.strip() or None)
            _notice(key, "已更新本地索引。续跑时会重新检查受影响的文献。")
    if not documents:
        return
    st.dataframe([{"引用键": d["citation_key"], "标题": d["title"], "作者": "、".join(d["authors"]),
                   "年份": d["year"], "页数": d["pages"], "片段": d["fragments"], "版本": d["version"][:12]}
                  for d in documents], hide_index=True, width="stretch")
    query = st.text_input("检索本地原文", placeholder="输入关键词或论点", key=key + "query")
    if query.strip():
        hits = project.library.search(query, limit=5, rounds=1)
        if not hits:
            st.info("当前项目中没有匹配片段。")
        for hit in hits:
            _passage(hit)


def _memory(project, key):
    memory = project.memory
    st.subheader("项目长期记忆")
    st.caption("有效记忆可进入本项目的模型上下文。更正、删除或失效后，后续运行会重新检查输入版本。")
    with st.form(key + "new", clear_on_submit=True):
        text = st.text_area("新增记忆", key=key + "text")
        source = st.text_input("来源", placeholder="例如，研究者审批或实验记录", key=key + "source")
        source_version = st.text_input("来源版本（选填）", key=key + "source_version")
        days = st.number_input("有效天数（0 表示长期有效）", min_value=0, value=0, key=key + "days")
        if st.form_submit_button("保存记忆"):
            if not text.strip() or not source.strip():
                st.warning("记忆内容和来源均不能为空。")
            else:
                memory.remember(text.strip(), source.strip(), source_version=source_version.strip() or None,
                                expires_at=time.time() + days * 86400 if days else None)
                _notice(key, "已保存项目记忆。")
    entries = memory.list(include_inactive=True)
    if not entries:
        st.caption("当前项目还没有记忆。")
        return
    by_key = {entry["key"]: entry for entry in entries}
    choice = st.selectbox("查看已有记忆", list(by_key), key=key + "selected",
                          format_func=lambda k: by_key[k]["text"][:50])
    row = by_key[choice]
    item = f"{key}{choice}_{row['version']}_"
    expiry = _when(row["expires_at"]) if row["expires_at"] else "长期"
    st.caption(f"版本 {row['version']} · 来源版本 {row['source_version'] or '未标记'} · "
               f"有效期 {expiry} · {'有效' if row['active'] else '已失效'}")
    content = st.text_area("修正内容", row["text"], key=item + "text")
    source = st.text_input("修正来源", row["source"], key=item + "source")
    if st.button("保存修正", key=item + "save"):
        memory.correct(choice, content.strip(), source.strip(), expected_version=row["version"])
        _notice(key, "已保存新版本。")
    ok = st.checkbox("确认从项目记忆中删除此条记录", key=item + "confirm")
    if st.button("删除记忆", disabled=not ok, key=item + "delete"):
        if not memory.delete(choice, expected_version=row["version"]):
            raise ValueError("记忆版本已变更，请刷新后再删除。")
        _notice(key, "已删除这条记忆。")


def _passage(hit):
    st.text(f"{hit['title']} · 第 {hit['page']} 页 · {hit['section'] or '未识别章节'}")
    st.code(hit["text"], language=None, wrap_lines=True)
    st.caption(f"片段 ID · {hit['evidence_id']}　原文版本 · {hit['version'][:12]}")


def _monitor(project, prefix):
    st.header("项目运行看板")
    choices = {"近 1 小时": 3600, "近 24 小时": 86400, "近 7 天": 604800}
    period = st.radio("统计范围", list(choices), horizontal=True, key=prefix + "period")
    st.button("刷新看板", key=prefix + "refresh")
    report = dashboard(project.root, user_id=project.owner["user"], project_id=project.owner["project"],
                       window_seconds=choices[period])
    alerts = report["alerts"]
    for warning in alerts:
        st.warning(warning)
    if not report["tasks"]:
        st.info("此时间范围暂无已结束任务。排队和限流数据仍可查看。")
    metrics = [
        ("已定稿 / 已结束", f"{report['completed']} / {report['tasks']}"),
        ("定稿成功率", f"{report['success_rate']:.1%}" if report["tasks"] else "—"),
        ("任务 P95", f"{report['p95_ms']/1000:.2f} 秒" if report["tasks"] else "—"),
        ("降级率", f"{report['degradation_rate']:.1%}" if report["tasks"] else "—"),
        ("排队中", report["queue_length"]), ("限流次数", report["throttles"]),
        ("熔断次数", report["circuits_opened"]), ("调用 P95", f"{report['attempt_p95_ms']:.1f} ms"),
    ]
    for group in (metrics[:4], metrics[4:]):
        for cell, (label, value) in zip(st.columns(4), group):
            cell.metric(label, value)
    st.caption("成功率按已结束任务的最新状态计算。降级草稿不计入定稿。")
    st.caption("Langfuse 最近一次推送 · " + (report.get("trace_export") or "暂无记录"))
    tasks = project.tasks()
    if tasks:
        task = st.selectbox("查看任务调用明细", [item["task_id"] for item in tasks], key=prefix + "trace_task")
        _trace(project.trace(task))


def _trace(trace):
    st.caption(f"追踪 ID · {trace['trace_id']}")
    if trace["pending_writes"]:
        st.warning("存在结果尚未确认的写入。请先与服务商核对，避免重复计费。")
        st.dataframe(trace["pending_writes"], hide_index=True, width="stretch")
    totals = st.columns([1, 1, 1.15, 1.5])
    for col, (label, value) in zip(totals, [
        ("调用尝试", trace["attempts"]), ("重试", trace["retries"]), ("Token", trace["tokens"]),
        ("含重试费用 (USD)", "单价不全" if trace["unpriced"] else f"{trace['cost']:.6f}"),
    ]):
        col.metric(label, value)
    if trace["unpriced"]:
        st.caption(f"共 {trace['unpriced']} 次调用缺少单价。已知部分合计 USD {trace['cost']:.6f}。")
    elif trace.get("estimated"):
        st.caption(f"含重试合计 USD {trace['cost']:.6f}，其中 {trace['estimated']} 次使用预估计费。")
    elif trace["cost"]:
        st.caption(f"含重试合计 USD {trace['cost']:.6f}。")
    if not trace["events"]:
        st.info("暂无调用记录。")
        return
    rows = [{"时间": _when(e["started"]), "节点": _node(e["node"] or ""), "事件": e["event"],
             "调用 ID": e.get("call_id"), "HTTP": e.get("http_status"),
             "依赖": e["provider"], "模型": e["model"], "接口": e["operation"],
             "尝试": e["attempt"], "状态": e["status"], "毫秒": round(e["elapsed"]*1000, 1),
             "Token": e["tokens"], "美元": None if e["source"] == "unknown" else e["cost"],
             "计费方式": e["source"]} for e in trace["events"]]
    st.dataframe(rows, hide_index=True, width="stretch")


def _reconcile(project, state, pending, key, prefix):
    if not pending or state["status"] in {"cancelled", "expired", "running"}:
        return
    st.subheader("核对未确认的写入")
    receipt = st.selectbox("待核对的回执", [item["receipt"] for item in pending], key=key + "receipt")
    key += receipt
    outcome = st.radio("供应商查询结果", ["尚未确认", "确认未执行", "确认已生成图像"],
                       horizontal=True, key=key + "outcome")
    if outcome == "尚未确认":
        return
    result = None
    if outcome == "确认已生成图像":
        file = st.file_uploader("上传供应商返回的原图", type=["png", "jpg", "jpeg"], key=key + "original")
        if not file:
            return
        project.figure(file.name, file.getvalue(), "", save=False)
        result = normalize_png(base64.b64encode(file.getvalue()).decode("ascii"))
    else:
        st.warning("确认未执行后，续跑时可以重新发起该请求。仅在供应商确认未执行时使用。")
    if st.button("提交回执核对结果", key=key + "resolve"):
        task = state["task_id"]
        resolve_write(project.root, task, *project.owner.values(), receipt,
                      not_executed=result is None, result=result)
        project.export(project.status(task))
        _notice(prefix, "回执已核对。当前操作没有发起新的模型调用。")


def _progress(state):
    items = state["nodes"]
    total = len(state["plan"])
    finished, rows = 0, []
    for step in state["plan"]:
        record = items.get(step["id"], {})
        status = record.get("status", "pending")
        if status in {"completed", "manual", "skipped", "cached", "degraded"}:
            finished += 1
        rows.append({"节点": _node(step["id"]), "状态": _STATES.get(status, status),
                     "执行者": record.get("agent") or "—", "尝试次数": record.get("attempts", 0),
                     "依赖": "、".join(map(_node, step["requires"])), "说明": record.get("reason") or ""})
    if total:
        st.progress(finished / total, text=f"节点进度　{finished} / {total}")
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    records = []
    for key, record in items.items():
        for call in record.get("skills", []):
            records.append({
                "节点": _node(key), "场景": call["operation"],
                "应用技能": "、".join(f"{s['name']} v{s['version']}" for s in call["applied"]) or "—",
                "预算不足跳过": "、".join(call["skipped_budget"]) or "—",
                "参考材料数": call["resources"], "指令用量": call["units"],
            })
    if records:
        with st.expander("技能使用记录"):
            st.dataframe(records, hide_index=True, width="stretch")
            st.caption("本机默认按 UTF-8 字节计量。缓存命中时展示原生成记录。")
    budget = state["budget"]
    st.caption(f"累计用时 {budget['elapsed']:.1f} 秒　修订与补检 {budget['rounds']} 轮　"
               f"复用节点 {budget['resumed']} 个　命中缓存 {budget['cache_hits']} 次")


def _running(project, task):
    cp = Checkpoint(project.root, *project.owner.values(), task)
    lock = try_lock(cp.runner)
    if lock is None:
        return True
    lock.close()
    return False


def _live(project, task, prefix):
    # Only this small status area refreshes automatically. No provider is called by polling.
    @st.fragment(run_every=2)
    def poll():
        future = st.session_state.get(prefix + "jobs", {}).get(task)
        if (future and future.done()) or (not future and not _running(project, task)):
            st.rerun()
        try:
            state = project.status(task)
        except FileNotFoundError:
            st.info("正在初始化任务。")
            return
        st.info("任务执行中。离开本页后，当前服务进程仍会继续处理。")
        _progress(state)
        if state["status"] == "running":
            if st.button("暂停任务", key=prefix + "pause"):
                project.decide(task, "pause", note="用户暂停", expected_version=state["plan_version"])
                st.rerun()
            _cancel(project, state, prefix + "live_")
    poll()


def _cancel(project, state, key):
    with st.expander("终止任务"):
        confirmed = st.checkbox("确认永久终止此任务，终止后无法续跑", key=key + "cancel_confirm")
        if st.button("取消任务", disabled=not confirmed, key=key + "cancel"):
            project.decide(state["task_id"], "cancel", note="用户取消", expected_version=state["plan_version"])
            st.rerun()


def _show_figures(project, state, key):
    figures = state["results"].get("plot", {}).get("figures", state["inputs"].get("figures", []))
    if not figures:
        return
    task_dir = Checkpoint(project.root, *project.owner.values(), state["task_id"]).directory
    asset_dir = project.root / "assets" / digest(project.owner)
    with st.expander("图表与图注", expanded=state["waiting"] == "final"):
        for i, item in enumerate(figures):
            path = Path(item["path"]).resolve()
            if not any(path.is_relative_to(directory) for directory in (task_dir, asset_dir)) or not path.is_file():
                st.warning(f"图 {i+1} 文件不可用，请重新上传。")
                continue
            data = path.read_bytes()
            if item.get("sha256") and sha256(data).hexdigest() != item["sha256"]:
                st.warning(f"图 {i+1} 内容发生变化，请重新核对。")
                continue
            st.text(f"图 {i+1} · {item.get('caption') or item.get('name') or path.name}")
            if path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                st.image(data, width="stretch")
            elif path.suffix.lower() == ".pdf":
                st.download_button(f"查看 PDF 配图 {i+1}", data, file_name=f"figure-{i+1}.pdf",
                                   mime="application/pdf", key=f"{key}figure{i}")
            if item.get("chart"):
                st.json(item["chart"], expanded=False)


def _outline(state):
    inputs, results = state["inputs"], state["results"]
    with st.expander("研究材料与写作设置", expanded=state["waiting"] == "plan"):
        st.text(inputs["goal"])
        st.code(inputs["experimental_log"], language=None, wrap_lines=True)
        for constraint in inputs.get("constraints", []):
            st.text(constraint)
        st.text(f"{inputs['template']} · {inputs['language']} · {inputs['model']}")
        st.caption("人工审批点 · " + ("、".join(GATES[k] for k in state["settings"]["approvals"]) or "未设置"))
    outline = results.get("outline")
    if outline:
        with st.expander("论文大纲与检索词", expanded=state["waiting"] == "outline"):
            st.text(outline.get("title", ""))
            st.dataframe([{"章节": _title(k), "范围": v} for k, v in outline["sections"].items()],
                         hide_index=True, width="stretch")
            st.text(" · ".join(outline.get("queries", [])))
            if outline.get("plotting_plan"):
                st.json(outline["plotting_plan"])
    citations = results.get("search", {}).get("citations", {})
    if citations:
        with st.expander("候选文献与原文", expanded=state["waiting"] == "evidence"):
            for key, paper in citations.items():
                st.text(f"{key}  ·  {paper['title']}")
                if not paper.get("evidence"):
                    st.caption("仅有元数据，不能作为已核验原文。")
                for hit in paper.get("evidence", []):
                    _passage(hit)
    if results.get("write"):
        with st.expander("全文与修改前版本", expanded=state["waiting"] == "final"):
            for name, row in results["write"].items():
                st.text(_title(name) + (" · 手工保护" if name in inputs.get("manual", {}) else ""))
                st.code(row["text"], language="latex", wrap_lines=True)
                if row.get("previous"):
                    st.caption("修订前")
                    st.code(row["previous"], language="latex", wrap_lines=True)


def _controls(project, state, key, prefix, trace):
    task, version, point = state["task_id"], state["plan_version"], state["waiting"]
    status = state["status"]
    inputs = state["inputs"]
    if status == "waiting":
        st.info(f"请核对{GATES[point]}，批准后可选择续跑。审批操作本身不会触发模型调用。")
        note = st.text_input("审批意见", key=key + "note")
        a, b = st.columns(2)
        if a.button("通过审批", key=key + "approve", type="primary"):
            project.decide(task, "approve", note=note, expected_version=version)
            _notice(prefix, "审批已记录。确认执行范围后可续跑。")
        if b.button("驳回并停止", key=key + "reject"):
            project.decide(task, "reject", note=note, expected_version=version)
            _notice(prefix, "已驳回。修改研究计划后可重新进行审批。")
    elif status in {"paused", "failed", "running", "draft"} and not trace["pending_writes"]:
        if status == "running":
            st.warning("上一次执行已中断，可从最近的有效节点恢复。")
        drawing = inputs.get("use_plotting", True) and not inputs.get("figures")
        allowed = _confirm(project, key, online=inputs["online_search"], drawing=drawing, model=inputs["model"])
        if st.button("确认续跑", disabled=not allowed, type="primary", key=key + "resume"):
            latest = project.status(task)
            if latest["epoch"] != state["epoch"] or _running(project, task):
                raise ValueError("任务状态已改变，请刷新后确认。")
            _start(project, task, None, prefix)
    if status not in {"cancelled", "expired", "completed"}:
        _cancel(project, state, key)


def _clean_diff(data):
    if isinstance(data, dict):
        return {k: _clean_diff(value) for k, value in data.items() if k != "path"}
    if isinstance(data, list):
        return [_clean_diff(value) for value in data]
    return data


def _preview(project, state, changes, key, prefix, uploads):
    task = state["task_id"]
    if st.button("预览修改影响", key=key + "preview"):
        impact = project.preview(task, changes)
        st.session_state[key + "impact"] = (digest(changes), impact)
    previous = st.session_state.get(key + "impact")
    if not previous or previous[0] != digest(changes):
        return
    impact = previous[1]
    if not impact["diff"]:
        st.info("输入与当前版本相同。")
        return
    st.text(f"受影响节点 · {'、'.join(_node(k) for k in impact['nodes']) or '无'}")
    st.text("需重新生成的产物 · " + ("、".join(Path(p).name for p in impact["artifacts"]) or "暂无已生成文件"))
    if impact.get("unpriced"):
        st.warning("以下节点尚未配置单价，新增总费用未知。")
        st.text("、".join(_node(k) for k in impact["unpriced"]))
    st.caption(f"已知部分预计新增费用 · USD {impact['estimated_cost']:.6f}")
    st.json(_clean_diff(impact["diff"]))
    note = st.text_input("修改说明", key=key + "note")
    if st.button("应用修改并暂停", key=key + "apply", type="primary"):
        for row in uploads:
            project.figure(*row)
        project.decide(task, "edit", changes, note=note, expected_version=impact["plan_version"])
        _notice(prefix, "变更已保存。下次续跑会根据新版本核对节点和审批记录。")


def _edit(project, state, key, prefix):
    inputs = state["inputs"]
    outline = state["results"].get("outline", {})
    sections = outline.get("sections", {})
    choices = ["研究计划", "配图与检索", "上下文预算"]
    uploads = []
    if sections:
        choices += ["章节范围", "手工正文", "大纲与检索词"]
    mode = st.radio("修改内容", choices, horizontal=True, key=key + "mode")
    key += mode + "_"
    if mode == "研究计划":
        goal = st.text_area("修改研究思路", inputs["goal"], height=140, key=key + "goal")
        log = st.text_area("修改实验记录", inputs["experimental_log"], height=160, key=key + "log")
        constraints = st.text_area("修改写作约束", "\n".join(inputs.get("constraints", [])), key=key + "constraints")
        changes = {"goal": goal, "experimental_log": log,
                   "constraints": [s.strip() for s in constraints.splitlines() if s.strip()]}
    elif mode == "配图与检索":
        figures = inputs.get("figures", [])
        keep = []
        for i, figure in enumerate(figures):
            if st.checkbox(f"保留配图 {i+1} · {figure.get('name','')}", value=True, key=f"{key}keep{i}"):
                keep.append(figure)
        uploads = _uploads(key)
        online = st.checkbox("允许公开学术检索", value=inputs["online_search"], key=key + "online")
        plotting = st.checkbox("无配图时自动绘图", value=inputs.get("use_plotting", True), key=key + "plot")
        additions = [project.figure(*row, save=False) for row in uploads]
        if uploads:
            st.caption("预览不会保存文件。应用修改时将把新配图保存在当前项目。")
        changes = {"online_search": online, "use_plotting": plotting, "figures": keep + additions}
    elif mode == "上下文预算":
        st.caption("按节点设置输入 Token 上限。关键内容超预算时会暂停，请提高相应预算或拆分研究材料。")
        current = inputs.get("prompt_limits", {})
        limits = {node: st.number_input(_node(node), value=current.get(node, value),
                                         min_value=1, key=key + node)
                  for node, value in PROMPT_LIMITS.items()}
        changes = {"prompt_limits": {k: v for k, v in limits.items() if k in current or v != PROMPT_LIMITS[k]}}
    elif mode == "大纲与检索词":
        title = st.text_input("论文标题", outline.get("title", ""), key=key + "title")
        queries = st.text_area("公开检索词，每行一组", "\n".join(outline.get("queries", [])), key=key + "queries")
        terms = [term.strip() for term in queries.splitlines() if term.strip()]
        if any(len(term) > 300 for term in terms) or len(terms) > 4:
            st.warning("最多 4 组公开检索词，每组不超过 300 个字符。")
            return
        draft = {k: v for k, v in outline.items() if k in ("sections", "dependencies", "plotting_plan")}
        changes = {"outline": {**draft, "title": title, "queries": terms}}
    else:
        section = st.selectbox("选择章节", list(sections), format_func=_title, key=key + "section")
        key += digest(section)
        if mode == "章节范围":
            text = st.text_area("修改后的研究范围", sections[section], key=key + "scope")
            changes = {"sections": {section: text}}
        else:
            manual = inputs.get("manual", {})
            current = manual.get(section, state["results"].get("write", {}).get(section, {}).get("text", ""))
            unlock = section in manual and st.checkbox("解除手工保护，允许重新生成", key=key + "unlock")
            st.caption("保存后，此章节仍参与事实核查。自动重写不会覆盖手工正文。")
            text = st.text_area("正文（LaTeX 片段）", current, height=230, disabled=bool(unlock), key=key + "body")
            if not unlock and not text.strip():
                return
            if not unlock:
                validate_fragment(text)
            changes = {"manual": {section: None if unlock else text}}
    _preview(project, state, changes, key, prefix, uploads)


def _audit(project, state, report, key, prefix):
    if report["issues"]:
        st.subheader("审稿问题")
        st.dataframe([{"章节": _title(item["section"]), "段落": str(item["paragraph"] or "未定位"),
                       "类型": item["type"], "建议": item["suggestion"]} for item in report["issues"]],
                     hide_index=True, width="stretch")
        with st.expander("查看问题证据"):
            st.json(report["issues"])
    if not report["audit"]:
        st.info("完成写作和核查后，此处将列出每个引用对应的原文。")
        return
    st.subheader("论点与原文")
    st.caption("请逐项阅读原文，确认语义、数值、单位和适用条件均支持当前表述。无原文时请先补充文献。")
    chosen = set()
    existing = set(state["inputs"].get("evidence_approvals", []))
    eligible = state["status"] not in {"cancelled", "expired", "running", "completed"}
    for i, item in enumerate(report["audit"]):
        verdict = "已核验" if item["supported"] else "待复核"
        label = f"{verdict} · {_title(item['section'])} 第 {item['paragraph']} 段 · {item['cite_key']}"
        with st.expander(label, expanded=not item["supported"]):
            st.text(item["claim"])
            st.caption(("文献存在" if item["exists"] else "文献未确认") + " · " +
                       _REASONS.get(item["reason"], item["reason"]))
            hit = item.get("evidence")
            if not hit:
                continue
            _passage(hit)
            active = project.library.lookup(hit["evidence_id"])
            if not active or any(hit[k] != active[k] for k in ("text", "version", "doc_id", "page")):
                st.warning("此原文已更新。请先重新核查。")
                continue
            approval = item.get("approval_id")
            if eligible and approval and not item["supported"]:
                if st.checkbox("我已查阅该片段，确认支持上述论点", key=f"{key}confirm_{i}_{approval}"):
                    chosen.add(approval)
    if chosen:
        if st.button("记录所选论点的核验结论", key=key + "record", type="primary"):
            changes = {"evidence_approvals": sorted(existing | chosen)}
            project.decide(state["task_id"], "edit", changes, note=f"人工核准 {len(chosen)} 处论点与原文",
                           expected_version=state["plan_version"])
            _notice(prefix, "核验记录已绑定当前论点和原文版本。请续跑以复查。")


def _files(project, state, report, key):
    task = state["task_id"]
    folder = Checkpoint(project.root, *project.owner.values(), task).directory
    st.subheader("交付报告")
    st.download_button("下载交付报告", report_text(report).encode("utf-8"), file_name="report.md",
                       mime="text/markdown", key=key + "report")
    st.download_button("下载核验数据", json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"),
                       file_name="report.json", mime="application/json", key=key + "json")
    if not report["files"]:
        st.caption("暂无稿件文件。任务完成审稿后可下载草稿，定稿通过后可下载 PDF。")
    for name, (label, mime) in _DOWNLOADS.items():
        if name not in report["files"]:
            continue
        path = Path(report["files"][name]).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            st.warning(f"{label} 文件不可用，请检查后续跑。")
            continue
        st.download_button("下载" + label, path.read_bytes(), file_name=path.name, mime=mime, key=key + name)


def _task(project, prefix, tasks):
    jobs = st.session_state.get(prefix + "jobs", {})
    ids = list(dict.fromkeys([*(item["task_id"] for item in tasks), *jobs]))
    if not ids:
        st.info("当前项目还没有任务，请先新建任务。")
        return
    task = st.selectbox("选择任务", ids, key=prefix + "task")
    future = jobs.get(task)
    if (future and not future.done()) or _running(project, task):
        _live(project, task, prefix)
        return
    if future and future.done():
        jobs.pop(task)
        if future.exception() is not None:
            st.error("工作进程中断，请检查配置和本地运行记录。")
            if task not in {t["task_id"] for t in tasks}:
                return
    state = project.status(task)
    key = prefix + digest([task, state["epoch"]])
    trace = project.trace(task)
    report = delivery(state)
    report.update({field: trace[field] for field in ("trace_id", "pending_writes", "degradations")})
    st.subheader(f"{STATUS[state['status']]} · 计划 v{state['plan_version']}")
    if state["reason"] and state["reason"] not in _ACTIONS:
        st.text(state["reason"])
    if trace["pending_writes"]:
        st.warning("尚有写入待核对，请先查看「调用明细」，确认供应商执行结果后再续跑。")
    if state["status"] == "paused" and state["approvals"] and state["approvals"][-1]["decision"] == "edit":
        st.info("已保存修改。以下展示上次运行结果，续跑后更新。")
    for line in report["gaps"] + report["notices"]:
        st.warning(line)
    if report["skipped"]:
        st.caption("已跳过 · " + "、".join(map(_node, report["skipped"])))
    st.caption(f"待核验引用 {len(report['unverified'])} 条　审稿问题 {len(report['issues'])} 项")
    pages = ["进度与审批", "修改计划", "引文核验", "交付文件", "审批记录", "调用明细"]
    page = st.radio("任务详情", pages, horizontal=True, key=key + "view", label_visibility="collapsed")
    if page == pages[0]:
        _outline(state)
        _show_figures(project, state, key)
        _controls(project, state, key, prefix, trace)
        _progress(state)
    elif page == pages[1]:
        if state["status"] in {"cancelled", "expired"}:
            st.info("已终止的任务保留历史记录，不能再修改。")
        else:
            _edit(project, state, key, prefix)
    elif page == pages[2]:
        _audit(project, state, report, key, prefix)
    elif page == pages[3]:
        _files(project, state, report, key)
    elif page == pages[4]:
        if not state["approvals"]:
            st.info("暂无审批或修改记录。")
        for entry in reversed(state["approvals"]):
            st.text(f"{_when(entry['at'])} · {_ACTIONS[entry['decision']]} {GATES.get(entry['point'], '')}"
                    f" · v{entry['before']} → v{entry['version']}")
            if entry["note"]:
                st.text(entry["note"])
            if entry["diff"]:
                st.json(_clean_diff(entry["diff"]))
    else:
        _trace(trace)
        _reconcile(project, state, trace["pending_writes"], key, prefix)


def _assistant(project, prefix, tasks):
    from research_core.agents.intent_agent import LABELS as INTENTS

    st.header("科研助手")
    st.caption("先查看任务类型和改写后的要求，再决定是否执行。会话保留最近 8 轮，24 小时无新消息后失效。")
    thread = _check_id(st.text_input("会话标识", value="default", key=prefix + "thread").strip())
    key = prefix + "ask_" + digest(thread)[:16]
    assistant = project.assistant(thread)
    version, turns = assistant.sessions.read(thread)
    if turns:
        with st.expander(f"本会话的 {len(turns)} 条请求"):
            for item in turns:
                st.text(INTENTS[item["intent"]] + " · " + item["original"])
            confirmed = st.checkbox("确认清除此会话", key=key + "clear_" + version)
            if st.button("清除短期记忆", disabled=not confirmed, key=key + "forget"):
                assistant.clear()
                st.rerun()
    request = st.text_area("本轮写作需求", placeholder="例如，把这次实验画成分组柱状图，保留基线和消融组。",
                           max_chars=2000, key=key + "text")
    local = st.checkbox("仅用本地规则和模板", value=bool(configuration_errors()), key=key + "local")
    if not local:
        st.caption("将本轮请求及本会话最近的相关请求发给已配置的文本模型，可能产生费用。")
    if st.button("识别意图并改写", type="primary", key=key + "preview"):
        with st.spinner("正在解析请求"):
            turn = assistant.preview(request, use_model=not local)
        version = turn["version"]
    elif turns:
        turn = turns[-1]
    else:
        return
    intent = turn["intent"]
    st.subheader("最近一次预览")
    st.text(turn["original"])
    label = INTENTS[intent] + (" · " + _title(turn["section"]) if turn["section"] else "")
    backend = "模型" if turn["source"] == "model" else "规则"
    st.write(f"{label}　{backend}判断　置信度 {turn['confidence']:.2f}")
    if turn["model"] and (turn["source"] == "rule" or turn["rewrite_source"] == "template"):
        st.warning("模型未能完成全部步骤，已降级。请核对下面的要求。")
    with st.expander("调用与降级记录"):
        st.json({k: turn[k] for k in ("source", "reason", "rewrite_source", "rewrite_reason", "usage")})
    if intent == "clarify":
        st.info(turn["question"])
        return
    st.code(turn["prompt"], language=None, wrap_lines=True)
    if turn["keywords"]:
        st.text("检索关键词　" + "、".join(turn["keywords"]))
    key += version
    if request.strip() and request.strip() != turn["original"]:
        st.info("输入已变更，请重新识别后操作。")
        return
    if turn["memory_version"] != project.versions()["memory_version"]:
        st.warning("项目记忆已更新，请重新解析。")
        return
    if intent == "paper":
        if st.button("带入新建任务", key=key + "new"):
            st.session_state[prefix + "proposal"] = assistant.instruction(assistant.latest(version))
            st.rerun()
        return
    if intent in ("section", "verify"):
        options = [t["task_id"] for t in tasks]
        if intent == "section" and not options:
            st.info("请先创建一篇论文，再选择需要修订的章节。")
            return
        task = st.selectbox("目标任务", options if intent == "section" else [None, *options],
                            format_func=lambda value: value or "只查找候选证据", key=key + "task")
        if intent == "section":
            state = project.status(task)
            plan = state["plan_version"]
            st.caption(f"将更新计划 v{plan} 的{_title(turn['section'])}修订要求。应用后任务暂停，确认续跑才会调用模型。")
            if st.button("应用单章修订要求", key=key + digest([task, plan])):
                assistant.stage_section(version, task, plan)
                st.session_state[prefix + "open"] = task
                st.rerun()
            return
    else:
        task = None
    if intent == "plot":
        st.caption("独立绘图使用实验数值，生成示意图请在新建任务中配置。")
        log = st.text_area("绘图实验记录", key=key + "log")
        allowed = _confirm(project, key + digest(log), online=False, drawing=False)
        if not st.button("生成数据图", disabled=not allowed, key=key + "plot"):
            return
        result = asyncio.run(assistant.execute(version, log=log))
        if result.get("figures"):
            for fig in result["figures"]:
                st.image(Path(fig["path"]).read_bytes(), caption=fig["caption"])
            return
    elif st.button("执行本地检索" if intent == "search" else "执行本地核查", key=key + "localrun"):
        result = asyncio.run(assistant.execute(version, task=task))
    else:
        return
    st.json(result)


def render():
    """Render the workspace from the existing app or as a standalone Streamlit page."""
    root = Path(os.environ.get("ORCHESTRA_ROOT") or DEFAULT_ROOT).expanduser()
    user = os.environ.get("ORCHESTRA_USER", "").strip() or "local"
    st.sidebar.title("PaperPilot")
    st.sidebar.caption("基于多智能体协作的科研论文写作与智能审校平台")
    st.sidebar.text(f"当前用户 · {user}")
    project_id = st.sidebar.text_input("项目标识", value="default", key="paperpilot_project",
                                       help="输入不同的项目标识即可创建或切换项目。").strip()
    try:
        project = Project(root, user, _check_id(project_id))
        prefix = "wb_" + digest([str(project.root), user, project_id])[:20] + "_"
        if prefix + "proposal" in st.session_state:
            st.session_state[prefix + "page"] = _PAGES[0]
        pending = st.session_state.pop(prefix + "open", None)
        if pending:
            st.session_state[prefix + "page"] = _PAGES[1]
            st.session_state[prefix + "task"] = pending
        page = st.sidebar.radio("工作区", _PAGES, key=prefix + "page")
        tasks = project.tasks()
        st.sidebar.caption(f"本地任务 {len(tasks)} 个　文献 {len(project.library.documents())} 篇")
        st.sidebar.caption("仅供可信单机环境使用。用户身份由服务端提供。")
        if message := st.session_state.pop(prefix + "message", None):
            st.success(message)
        if page == _PAGES[0]:
            _new(project, prefix)
        elif page == _PAGES[1]:
            st.header("任务与审批")
            _task(project, prefix, tasks)
        elif page == _PAGES[2]:
            st.header("文献与记忆")
            section = st.radio("项目资料", ["论文库", "长期记忆"], horizontal=True, key=prefix + "resource")
            if section == "论文库":
                _library(project, prefix)
            else:
                _memory(project, prefix)
        elif page == _PAGES[4]:
            _assistant(project, prefix, tasks)
        else:
            _monitor(project, prefix)
    except UnicodeDecodeError:
        st.error("文件无法按 UTF-8 读取，请转为 UTF-8 后重试。")
    except GatewayError as exc:
        st.error(str(exc))
    except ValueError as exc:
        st.error("请检查当前输入。")
        st.text(str(exc))
    except (OSError, sqlite3.Error):
        st.error("本地文件或数据库不可用，请核对文件和目录权限后重试。")


if __name__ == "__main__":
    st.set_page_config(page_title="PaperPilot · 科研论文写作与智能审校", layout="wide")
    render()
