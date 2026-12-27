"""Shared project interface. Checkpoints, source assets and reports stay local."""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime
from functools import cached_property
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image

from research_core.agents.agent_registry import AgentRegistry
from research_core.common.file_utils import atomic_json, atomic_write_bytes
from research_core.common.hash_utils import digest
from research_core.config.constants import DEFAULT_ROOT
from research_core.llm.model_config import IMAGE_MODEL, TEXT_MODEL
from research_core.manuscript import FIELDS, template, validate_fragment
from research_core.memory import MemoryStore
from research_core.prompts.system_prompt import PROMPT_LIMITS, PROMPT_VERSION
from research_core.rag.evidence_library import EvidenceLibrary
from research_core.runtime.reliability import stats
from research_core.workflow import Settings, Workflow
from research_core.workflow.checkpoint import Checkpoint

STATUS = {"completed": "已定稿", "waiting": "等待审批", "paused": "已暂停", "running": "执行中",
          "cancelled": "已取消", "rejected": "已驳回", "expired": "已过期", "failed": "失败", "draft": "降级草稿"}
LABELS = dict(zip(FIELDS, ("摘要", "引言", "相关工作", "方法", "实验", "结论")))
GATES = {"plan": "研究计划", "outline": "大纲", "evidence": "关键证据", "final": "最终稿"}


def _validate_options(changes):
    for k in ("model", "image_model"):
        if k in changes and (not isinstance(changes[k], str) or not changes[k].strip()
                             or len(changes[k]) > 160 or any(c.isspace() for c in changes[k])):
            raise ValueError("请提供有效的模型标识。")
    for k in ("goal", "experimental_log"):
        if k in changes and not isinstance(changes[k], str):
            raise ValueError("研究思路和实验记录必须为字符串。")
    if "constraints" in changes and (
        not isinstance(changes["constraints"], list)
        or not all(isinstance(s, str) for s in changes["constraints"])
    ):
        raise ValueError("约束必须为文本列表。")
    if "cutoff" in changes:
        month = changes["cutoff"]
        if not isinstance(month, str) or not re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[0-2])", month):
            raise ValueError("检索截止月格式为 YYYY-MM。")
    if "critic_rounds" in changes:
        rounds = changes["critic_rounds"]
        if type(rounds) is not int or rounds < 0:
            raise ValueError("绘图修订轮数须为非负整数。")
    if "manual" in changes:
        if not isinstance(changes["manual"], dict):
            raise ValueError("请按章节提供手工正文。")
        for text in changes["manual"].values():
            if text is not None:
                validate_fragment(text)


def delivery(state):
    result = state["results"]
    review = result.get("review", {})
    # Also handle pre-upgrade checkpoints saved after editing but before resuming.
    pending_recheck = review.get("pending_recheck", False) or any(
        result.get("write", {}).get(k, {}).get("text") != text
        for k, text in state.get("inputs", {}).get("manual", {}).items()
    )
    if pending_recheck:
        review = {}
    skipped = [k for k, v in state["nodes"].items() if v["status"] == "skipped"]
    audit = review.get("audit", [])
    pending = [i for i in audit if not i["supported"]]
    files = {k: v for k, v in result.get("compile", {}).items()
             if k in {"tex", "bib", "log", "archive"} or k == "pdf" and state["status"] == "completed"}
    if pending_recheck:
        files = {}
    if review.get("draft"):
        files["draft"] = review["draft"]
    return {"task_id": state["task_id"], "plan_version": state["plan_version"],
            "status": state["status"], "reason": state["reason"], "waiting": state["waiting"],
            "skipped": skipped, "gaps": state["gaps"], "notices": result.get("search", {}).get("notices", []),
            "unverified": pending, "audit": audit, "issues": review.get("issues", []),
            "derivations": review.get("derivations", []),
            "pending_recheck": pending_recheck, "budget": state["budget"], "files": files}


def report_text(report):
    b = report["budget"]
    cost = ("部分调用缺少单价" if b.get("unpriced") else f"USD {b['cost']:.6f}")
    reason = " · " + report["reason"] if report["reason"] else ""
    lines = [f"# PaperPilot 交付报告 · {report['task_id']}", "",
             f"计划版本 {report['plan_version']} · {STATUS[report['status']]}{reason}",
             f"用时 {b['elapsed']:.2f} 秒，消耗 {b['tokens']} Token，重试 {b['retries']} 次，费用 {cost}。", "",
             "## 待办和降级", ""]
    if report["waiting"]:
        lines.append(f"- 请审批{GATES[report['waiting']]}。")
    if report["skipped"]:
        lines.append("- 已跳过 " + "、".join(report["skipped"]))
    if report.get("trace_id"):
        lines.append(f"- 追踪 ID `{report['trace_id']}`，其中 {b.get('estimated', 0)} 次调用使用了预估用量。")
    for event in report.get("degradations", []):
        lines.append(f"- {event['node']} · {event['provider']} · {event['status']} → {event['operation']}")
    for gap in report["gaps"] + report["notices"]:
        lines.append("- " + gap)
    if report.get("pending_recheck"):
        lines.append("- 稿件已变更，续跑后重新核验。")
    else:
        lines.append(f"- 尚待核验 {len(report['unverified'])} 条引用，审稿发现 {len(report['issues'])} 项问题。")
    if report.get("pending_writes"):
        lines.append("- 有未确认的写入，请先与服务商核对再恢复。")
    for issue in report["issues"]:
        lines.append(f"- {issue['section']} 第 {issue['paragraph']} 段 · {issue['type']} · {issue['suggestion']}")
    lines.extend(["", "## 论点与原文", ""])
    for entry in report["audit"]:
        hit = entry.get("evidence") or {}
        verdict = "已核验" if entry["supported"] else "待复核"
        lines.extend([f"- {entry['section']} 第 {entry['paragraph']} 段 · {entry['cite_key']} · {verdict}",
                      "  " + entry["claim"]])
        if hit:
            lines.extend([f"  第 {hit['page']} 页 · {hit['section']} · {hit['evidence_id']}", "  " + hit["text"]])
    lines += ["", "## 本地文件", "", *(f"- {name}  `{path}`" for name, path in report["files"].items())]
    return "\n".join(lines) + "\n"


class Project:
    def __init__(self, root=DEFAULT_ROOT, user="local", project="default", *, settings=None, agents=None,
                 stores=None):
        self.root = Path(root).resolve()
        self.owner = dict(user=user, project=project)
        self.stores = stores
        self.library = stores.library if stores else EvidenceLibrary(self.root, user, project)
        self.memory = stores.memory if stores else MemoryStore(self.root, user, project)
        self.settings = settings or Settings(model=TEXT_MODEL, prompt_version=PROMPT_VERSION)
        if self.settings.model == "default":
            self.settings = replace(self.settings, model=TEXT_MODEL)
        if self.settings.prompt_version == "1":
            self.settings = replace(self.settings, prompt_version=PROMPT_VERSION)
        if agents is not None:
            self.agents = agents

    @cached_property
    def agents(self):
        return AgentRegistry()

    @cached_property
    def workflow(self):
        return Workflow(self.root, self.agents.handlers(), self.settings,
                        skills=self.agents.skills, publication_guard=self.memory.publication,
                        checkpoint_factory=self.stores.checkpoint if self.stores else Checkpoint)

    def assistant(self, thread):
        from research_core.services.assistant_service import ResearchAssistant
        return ResearchAssistant(self, thread)

    def versions(self):
        return {"library_version": digest(self.library.documents()),
                "memory_version": digest(self.memory.list())}

    def figure(self, name, data, caption, *, save=True):
        ext = Path(name).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".pdf") or len(data) > 25 * 1024 * 1024:
            raise ValueError("配图仅接受不超过 25 MB 的 PNG、JPEG 或 PDF。")
        if ext != ".pdf":
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > 16_777_216 or image.format not in ("JPEG", "PNG"):
                    raise ValueError("配图尺寸或格式不受支持。")
                ext = ".png" if image.format == "PNG" else ".jpg"
                image.verify()
        elif not data.startswith(b"%PDF-"):
            raise ValueError("配图 PDF 格式不正确。")
        key = sha256(data).hexdigest()
        path = self.root / "assets" / digest(self.owner) / (key + ext)
        if save:
            atomic_write_bytes(path, data)
        return {"name": Path(name).name, "path": str(path), "caption": caption, "sha256": key}

    def from_folder(self, path, **kwargs):
        path = Path(path).resolve()
        if not path.is_dir():
            raise ValueError("研究材料目录不存在。")
        def read(name):
            file = path / name
            if not file.resolve().is_relative_to(path):
                raise ValueError("材料必须位于指定目录内。")
            return file.read_text(encoding="utf-8").strip() if file.is_file() else ""
        figures = []
        info = json.loads(read("figures/info.json") or "[]")
        if not (path / "figures/info.json").exists():
            info = [{"name": f.name} for f in sorted((path / "figures").glob("*"))
                    if f.is_file() and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".pdf")]
        if not isinstance(info, list) or not all(isinstance(item, dict) and
            isinstance(item.get("name"), str) and isinstance(item.get("caption", ""), str) for item in info):
            raise ValueError("figures/info.json 必须包含文件名和可选的图注。")
        for row in info:
            file = path / "figures" / row["name"]
            if not file.resolve().is_relative_to(path / "figures"):
                raise ValueError("配图路径不合法。")
            figures.append(self.figure(file.name, file.read_bytes(), row.get("caption", "")))
        for file in sorted((path / "papers").glob("*.pdf")):
            if not file.resolve().is_relative_to(path / "papers"):
                raise ValueError("文献路径不合法。")
            metadata = json.loads(read(file.with_suffix(".json").relative_to(path)) or "{}")
            if not isinstance(metadata, dict) or set(metadata) - {"title", "authors", "year", "doi", "doc_id", "venue"}:
                raise ValueError("请检查论文元数据字段。")
            self.library.index_pdf(file, **metadata)
        return self.inputs(read("idea_sparse.md"), read("experimental_log.md"), figures=figures, **kwargs)

    def inputs(self, goal, log, *, figures=(), language="zh", template_name="cvpr2025",
               online_search=False, use_plotting=True, cutoff=None, critic_rounds=1, image_model=IMAGE_MODEL):
        template(template_name)
        if language not in ("zh", "en"):
            raise ValueError("请选择中文或英文。")
        cutoff = cutoff or datetime.now().strftime("%Y-%m")
        _validate_options(dict(critic_rounds=critic_rounds, image_model=image_model,
                               model=self.settings.model, cutoff=cutoff, goal=goal, experimental_log=log))
        return self.workflow.bind_skills({"goal": goal.strip(), "experimental_log": log.strip(), "figures": list(figures),
                "language": language, "template": template_name, "cutoff": cutoff,
                "online_search": online_search, "use_plotting": use_plotting,
                "model": self.settings.model, "image_model": image_model, "critic_rounds": critic_rounds,
                "revision_limit": self.settings.max_rounds, **self.versions()})

    def tasks(self):
        if self.stores:
            return self.stores.tasks()
        area = self.root / "workflow" / digest(list(self.owner.values()))
        tasks = []
        for path in sorted(area.glob("*/checkpoint.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            data = json.loads(path.read_bytes())
            tasks.append({k: data[k] for k in ("task_id", "plan_version", "status", "waiting")})
        return tasks

    def status(self, task):
        return self.workflow.status(task, **self.owner)

    async def run(self, task, inputs=None):
        with self.memory.snapshot() as version:
            return await self._run_frozen(task, inputs, version)

    async def _run_frozen(self, task, inputs, version):
        if inputs is None:
            current = self.status(task)
            if self.trace(task)["pending_writes"] and current["status"] not in {"cancelled", "expired"}:
                from research_core.runtime.reliability import GatewayError
                raise GatewayError("uncertain_write")
            if current["status"] not in {"waiting", "rejected", "expired", "cancelled"}:
                refreshed = {**current["inputs"], "memory_version": version,
                             "library_version": digest(self.library.documents())}
                if refreshed != current["inputs"]:
                    inputs = refreshed
        else:
            inputs = {**inputs, "memory_version": version}
        state = await self.workflow.run(task, inputs, **self.owner)
        self.export(state)
        return state

    def preview(self, task, changes):
        self._check_edits(task, changes)
        return self.workflow.preview(task, changes, **self.owner)

    def _check_edits(self, task, changes):
        _validate_options(changes)
        allowed = {"goal", "experimental_log", "sections", "manual", "constraints",
                   "evidence_approvals", "use_plotting", "figures", "online_search", "outline",
                   "prompt_limits", "cutoff", "image_model", "critic_rounds"}
        if set(changes) - allowed:
            raise ValueError("仅支持修改研究材料、大纲、章节、检索与审批内容。")
        if "prompt_limits" in changes:
            limits = changes["prompt_limits"]
            if not isinstance(limits, dict) or any(
                name not in PROMPT_LIMITS or type(value) is not int or value < 1
                for name, value in limits.items()
            ):
                raise ValueError("请提供节点名称和正整数 Token 预算。")
        if "outline" in changes and changes["outline"] is not None:
            outline = changes["outline"]
            if not isinstance(outline, dict) or set(outline) - {
                "sections", "dependencies", "title", "queries", "plotting_plan"
            } or not {"sections", "title", "queries", "plotting_plan"}.issubset(outline):
                raise ValueError("请提供完整的大纲。")
        if "figures" in changes:
            if not isinstance(changes["figures"], list):
                raise ValueError("请提供配图列表。")
            folder = self.root / "assets" / digest(self.owner)
            for item in changes["figures"]:
                if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                        or not Path(item["path"]).resolve().is_relative_to(folder)
                        or not isinstance(item.get("caption", ""), str)):
                    raise ValueError("请先将图片导入当前项目。")
        if "evidence_approvals" in changes and (
            not isinstance(changes["evidence_approvals"], list)
            or not all(isinstance(item, str) for item in changes["evidence_approvals"])
        ):
            raise ValueError("请提供核验标识列表。")
        if changes.get("evidence_approvals"):
            state = self.status(task)
            valid = set()
            for row in state["results"].get("review", {}).get("audit", []):
                hit = row.get("evidence")
                if hit and row.get("approval_id") and self.library.lookup(hit["evidence_id"]):
                    valid.add(row["approval_id"])
            valid.update(state["inputs"].get("evidence_approvals", []))
            if set(changes["evidence_approvals"]) - valid:
                raise ValueError("只可审批当前任务有原文片段的论点。")

    def decide(self, task, action, changes=None, note="", expected_version=None):
        if changes:
            self._check_edits(task, changes)
        state = self.workflow.decide(task, action, changes, note,
                                     expected_version=expected_version, **self.owner)
        self.export(state)
        return state

    def trace(self, task):
        return stats(self.root, task, *self.owner.values())

    def export(self, state):
        task = state["task_id"]
        folder = self.workflow.checkpoint(self.root, *self.owner.values(), task).directory / "delivery" / str(state["epoch"])
        report = delivery(state)
        trace = self.trace(task)
        report.update(trace_id=trace["trace_id"], pending_writes=trace["pending_writes"],
                      degradations=trace["degradations"])
        atomic_json(folder / "report.json", report)
        atomic_write_bytes(folder / "report.md", report_text(report).encode())
        return {**report, "report": str(folder / "report.md"), "json": str(folder / "report.json")}
