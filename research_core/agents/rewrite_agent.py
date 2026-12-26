"""Turn a rough request into a bounded instruction, separate from document retrieval."""
import json
import re

from research_core.llm.llm_client import structured_call
from research_core.prompts.rewrite_prompt import DIRECTIVES, INSTRUCTION
from research_core.runtime.reliability import GatewayError, degrade

from .intent_agent import LABELS, SECTIONS, decode, follows

_BOUND = re.compile(
    r"(?:不超过|不得超过|至少|最多|不少于|不低于|严格少于|少于|小于|大于|低于|高于|超过|"
    r"less than|fewer than|no more than|at most|at least|under|more than|[<>]=?|[≤≥])"
    r"\s*\d+(?:[.,]\d+)*(?:%|％)?", re.I)


def _numbers(text):
    return set(re.findall(r"[+-]?\d+(?:[.,]\d+)*(?:%|％)?", text))


def _keywords(text):
    cleaned = re.sub(r"帮我|麻烦|请|搜索|检索|查找|找一下|找几篇|相关文献|相关文章|参考文献|"
                     r"\b(?:please|find|on|papers?|about|search|for|the|give|me)\b", " ", text, flags=re.I)
    return re.findall(r"[\w+.-]+", cleaned)[:12]


def _parse(raw, original, material):
    row = decode(raw)
    if not isinstance(row, dict):
        raise ValueError()
    prompt, terms = row["prompt"], row["keywords"]
    if (not isinstance(prompt, str) or not 8 <= len(prompt.strip()) <= 2400
            or not isinstance(terms, list) or len(terms) > 12
            or any(not isinstance(k, str) or not 1 <= len(k.strip()) <= 100 for k in terms)):
        raise ValueError()
    prompt = prompt.strip()
    if (not _numbers(original).issubset(_numbers(prompt))
            or _numbers(prompt + " " + " ".join(terms)) - _numbers(material)):
        raise ValueError("数量约束不一致")
    if re.search(r"不要|不许|不得|禁止|无需|别|不改|不动|不写|\b(?:not|never|without|no)\b", original, re.I):
        if not re.search(r"不|无|禁止|保留|避免|仅|别|只|\b(?:not|never|without|no|only|avoid|preserve|exclude)\b", prompt, re.I):
            raise ValueError("缺少限制条件")
    anchors = re.findall(r"\\cite\{[^}]+\}|10\.\d{4,9}/[a-zA-Z0-9_.:/-]+", original)
    if any(word not in prompt for word in anchors) or any(
            phrase.casefold() not in prompt.casefold() for phrase in _BOUND.findall(original)):
        raise ValueError("缺少来源标识或数值边界变化")
    if any(term.casefold() in prompt.casefold() and term.casefold() not in material.casefold()
           for term in ("实验记录", "实验日志", "experimental log", "实验报告")):
        raise ValueError("增加了未指定的来源")
    return prompt, list(dict.fromkeys(k.strip() for k in terms))


class RewriteAgent:
    def rewrite(self, text, decision, recent, *, model=None, instructions=""):
        prior = []
        if recent and (follows(text) or recent[-1]["intent"] == "clarify"):
            prior = [t["original"] for t in recent[-2:]]
        material = "\n".join([*prior, text])
        if decision.intent == "clarify":
            return {"prompt": "", "keywords": [], "rewrite_source": "skipped", "rewrite_reason": "clarify"}
        target = SECTIONS.get(decision.section, "")
        instruction = DIRECTIVES[decision.intent]
        payload = dict(request=text, preceding=prior, deliverable=LABELS[decision.intent],
                       section=target, preserve=_BOUND.findall(text))
        reason = ""
        if model:
            try:
                prompt, keywords = structured_call(
                    model, "rewrite", INSTRUCTION + instructions, json.dumps(payload, ensure_ascii=False),
                    lambda value: _parse(value, text, material), 512)
                return {"prompt": prompt, "keywords": keywords or _keywords(material),
                        "rewrite_source": "model", "rewrite_reason": ""}
            except GatewayError as exc:
                if exc.code == "cancelled":
                    raise
                reason = exc.code
                degrade(reason, "rewrite", "template")
        topic = ("上文要求　" + " / ".join(prior) + "\n") if prior else ""
        prompt = f"{topic}当前请求　{text}\n{target}{'　' if target else ''}{instruction}"
        return {"prompt": prompt, "keywords": _keywords(material),
                "rewrite_source": "template", "rewrite_reason": reason}
