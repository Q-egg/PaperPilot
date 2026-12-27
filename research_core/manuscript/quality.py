"""Check explicit author constraints independently of the generative reviewer."""
import re

from .text import CITE, REF, active, normalize_quoted_citations, paragraphs, prose, sentences


def _method_names(log):
    """Only recognize named rows and unambiguous name/metric lines in the log."""
    names = []
    table = False
    if not isinstance(log, str):
        return []
    for raw in log.splitlines():
        row = raw.strip().replace("**", "")
        if row.startswith("|"):
            cells = [s.strip() for s in row.strip("|").split("|")]
            if cells[0].casefold() in {"method", "model", "system", "方法", "模型", "系统"}:
                table = True
            elif table and any(re.search(r"\d", c) for c in cells[1:]):
                names.append(cells[0])
            continue
        table = False
        match = re.match(r"^(.{1,64}?)\s+(?:accuracy|precision|recall|f1|latency|score|loss|"
                         r"准确率|精确率|时延|延迟|召回率|得分|损失)\s*[:=：]\s*[-+]?\d", row, re.I)
        if match:
            names.append(match[1].strip())
    return list(dict.fromkeys(name for name in names if name))


def _mentioned(name, text):
    if name.isascii():
        return bool(re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text, re.I))
    return name in text


def title_conflict(title, log):
    """A comparative title must identify the measured systems, not background concepts."""
    if not title:
        return False
    sides = re.split(r"\s+(?:versus|vs\.?|compared (?:to|with))\s+", title, maxsplit=1, flags=re.I)
    if len(sides) != 2 and re.search(r"\b(?:comparison (?:of|between)|comparing)\b", title, re.I):
        sides = re.split(r"\s+(?:and|with)\s+", title, maxsplit=1, flags=re.I)
    if len(sides) != 2 and re.search(r"对比|比较|差异|优于|相比", title):
        sides = re.split(r"与|和|对比|相比|优于", title, maxsplit=1)
    if len(sides) != 2:
        return False
    names = _method_names(log)
    return len(names) == 2 and not any(
        _mentioned(a, sides[0]) and _mentioned(b, sides[1]) for a, b in (names, names[::-1])
    )


def grounded_title(title, inputs):
    log = inputs.get("experimental_log", "")
    if not title_conflict(title, log):
        return title
    a, b = _method_names(log)
    if inputs["language"] == "zh":
        return f"{a} 与 {b} 的实验结果比较"
    return f"Reported Results for {a} and {b}"


def author_limits(constraints):
    """Recognize explicit, section-wide requirements. Leave ambiguous requests to review."""
    text = "\n".join(constraints)
    words = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    text = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m: str(words.index(m[1].lower()) + 1),
                  text, flags=re.I)
    text = re.sub(r"[一二三四五六七八九十](?=\s*(?:句|[至到–～-]))",
                  lambda m: str("一二三四五六七八九十".index(m[0]) + 1), text)
    result = {}
    number = r"(\d{1,3})"
    around = r"(?:\s*(?:to|through|[-–—~～至到])\s*" + number + ")?"
    bounds = re.search(
        number + around + r"\s+(?:(?:short|concise|brief)\s+)?sentences?\s+(?:per|in (?:each|every))\s+(?:section|chapter)\b",
        text, re.I,
    ) or re.search(
        r"(?:每(?:个|一)?(?:章节|章|节)|(?:each|every) (?:section|chapter))[^。.!?\n\d]{0,36}"
        + number + around + r"\s*(?:句|(?:(?:short|concise|brief)\s+)?sentences?\b)", text, re.I,
    )
    if bounds:
        low, high = bounds.groups()
        prefix = text[max(0, bounds.start()-18):bounds.start(1)]
        if high and 0 < int(low) <= int(high):
            result.update(min_sentences=int(low), max_sentences=int(high))
        elif not high and int(low):
            if re.search(r"at least|不少于|至少", prefix, re.I):
                result["min_sentences"] = int(low)
            else:
                result["max_sentences"] = int(low)
                if re.search(r"exactly|恰好|必须为", prefix, re.I):
                    result["min_sentences"] = int(low)
    if re.search(r"(?:numbers|measurements|values|accuracies|results)\s+only in (?:the )?experiments?\b"
                 r"|(?:only|exclusively) (?:report |include )?(?:numbers|values|measurements) in (?:the )?experiments?"
                 r"|in (?:the )?experiments? (?:section|chapter)[^\n]{0,150}qualitative (?:language )?elsewhere"
                 r"|(?:仅|只)(?:在|限于)实验(?:章|节|部分).{0,16}(?:数字|数值|指标)"
                 r"|(?:数字|数值).{0,10}(?:只|仅).{0,6}实验(?:章|节|部分)", text, re.I):
        result["measurements_only_in_experiments"] = True
    if re.search(r"(?:cite only in|only cite in|citations? only in|restrict citations? to) (?:the )?related work\b"
                 r"|\bin (?:the )?related work\b[^\n]{0,500}\b(?:no|do not add) citations? elsewhere"
                 r"|(?:仅|只)(?:在|限于)相关工作.{0,8}(?:引用|引文)|(?:引用|引文).{0,8}(?:只|仅).{0,5}相关工作", text, re.I):
        result["citations_only_in_related"] = True
    return result


def sentence_count(text):
    return sum(
        bool(prose(sentence))
        for *_, block in paragraphs({"section": text})
        for _, sentence in sentences(normalize_quoted_citations(block))
    )


def author_rules(inputs):
    """Read explicit instructions from the constraint list and the writing goal."""
    return [*inputs.get("constraints", ()), inputs.get("goal", "")]


def section_limits(inputs, section):
    limits = author_limits(author_rules(inputs))
    if limits.pop("citations_only_in_related", False):
        limits["citations"] = ("Cite the supplied sources here in separate verbatim sentences."
                               if section == "related" else "No citations or quotations in this section.")
    if limits.pop("measurements_only_in_experiments", False):
        limits["results"] = ("State the reported values with units." if section == "experiments"
                             else "Qualitative prose only. Do not repeat numeric measurements here.")
    return limits


def layout_issues(sections, constraints, log, title):
    if title_conflict(title, log):
        yield {"type": "title", "section": "@title", "paragraph": 0, "evidence": title,
               "suggestion": "标题中的比较对象没有与日志中的方法对应，请核对方法名称和依据。"}
    limits = author_limits(constraints)
    for section, text in sections.items():
        total = sentence_count(text)
        if section != "related" and limits.get("citations_only_in_related") and CITE.search(active(text)):
            yield {"type": "citation_scope", "section": section, "paragraph": 1, "scope": "section",
                   "evidence": "citations_only_in_related",
                   "suggestion": "本章不得出现引文。只可合并已在相关工作中逐字核实的重复引文。"}
        if not limits.get("min_sentences", 0) <= total <= limits.get("max_sentences", float("inf")):
            yield {"type": "section_length", "section": section, "paragraph": 1,
                   "scope": "section", "evidence": {"sentence_count": total, **limits},
                   "suggestion": "按作者指定的整章句数范围重写，保留证据、数值和交叉引用。"}
        if section != "experiments" and limits.get("measurements_only_in_experiments"):
            for _, paragraph, _, _, visible in paragraphs({section: text}):
                content = CITE.sub("", REF.sub("", visible))
                if re.search(r"\d\s*(?:\\?%|ms\b|s\b|毫秒|秒|个百分点)", content):
                    yield {"type": "measurement_scope", "section": section, "paragraph": paragraph,
                           "scope": "section", "evidence": "measurements_only_in_experiments",
                           "suggestion": "本章只作定性描述，具体测量值应保留在实验章节。"}
