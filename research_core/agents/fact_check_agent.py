"""Source-bound fact checks and conservative, paragraph-local revisions."""
import re
from collections import defaultdict
from pathlib import Path

from research_core.common.hash_utils import scope_digest as digest
from research_core.figures.chart_validator import _NUMBER, Measurements
from research_core.manuscript.figure_refs import figure_aliases, figure_label
from research_core.manuscript.quality import layout_issues
from research_core.manuscript.text import CITE, GRAPHIC, LABEL, REF, active, paragraphs
from research_core.rag.citation_verifier import claims


def _review_notes(review):
    """Accept structured findings or the existing AgentReview output."""
    if not review:
        return
    if isinstance(review, list):
        yield from review
    elif isinstance(review, dict) and "issues" in review:
        yield from review["issues"]
    elif isinstance(review, dict) and "section" not in review:
        for name in ("Weaknesses", "Questions", "Limitations"):
            notes = review.get(name, [])
            for note in notes if isinstance(notes, list) else [notes]:
                if note:
                    yield {"type": name.lower(), "suggestion": str(note)}
    else:
        yield review


def _normalize_review(blocks, review):
    for note in _review_notes(review):
        item = note if isinstance(note, dict) else {"suggestion": str(note)}
        section = str(item.get("section", ""))
        try:
            number = int(item.get("paragraph", 0))
        except (TypeError, ValueError):
            number = 0
        quote = item.get("quote")
        if isinstance(quote, str) and quote:
            matches = [(s, n) for (s, n), text in blocks.items() if quote in text and (not section or s == section)]
            if len(matches) == 1:
                section, number = matches[0]
            elif (section, number) not in matches:
                section, number = "", 0
        if (section, number) not in blocks:
            number = 0
        yield {"section": section, "paragraph": number, "type": item.get("type") or "review",
               "evidence": item.get("evidence") or quote or item.get("problem", ""),
               "suggestion": item.get("suggestion") or item.get("suggested_fix") or
                             item.get("problem") or "请人工复核审稿意见。",
               "source": "review"}


def _citations(library, sections, citations, approvals, blocks, audit):
    if audit is not None:
        rows = audit
    elif library is not None:
        rows = library.audit(sections, citations, approvals=approvals)
    else:
        rows = [{**row, "exists": False, "supported": False, "evidence": None,
                 "reason": "missing_library"} for row in claims(sections)]
    for row in rows:
        if row["supported"]:
            continue
        key = row["cite_key"]
        alternatives = library.supporting_keys(row["claim"], citations) if library else []
        block = blocks[row["section"], row["paragraph"]]
        group = block[row["start"]:row["end"]]
        replacement = None
        if len(alternatives) == 1 and alternatives[0] != key:
            candidate = alternatives[0]
            keys = [k.strip() for k in group.split(",")]
            if keys.count(key) == 1 and candidate not in keys:
                replacement = re.sub(r"(^|,)(\s*)" + re.escape(key) + r"(?=\s*(?:,|$))",
                                     lambda m: m[1] + m[2] + candidate, group)
        suggestion = f"补检并人工核对引用 {key} 与论点的对应关系。"
        if replacement:
            suggestion = f"将引用 {key} 改为可定位到原文的 {alternatives[0]}。"
        elif row.get("reason") == "context_review_required":
            suggestion = "引号内文字已有原文支持。保留准确引文，分开处理未经证实的外围解释。"
        yield {**row, "type": "citation", "actual": group, "replacement": replacement,
               "alternatives": alternatives, "suggestion": suggestion}


def _references(parts, figures):
    labels = defaultdict(list)
    names = set()
    for section, number, _, _, visible in parts:
        for match in LABEL.finditer(visible):
            labels[match[1]].append((section, number))
    for alias in figure_aliases(figures):
        labels[alias].append(("@figures", 0))
    for i, figure in enumerate(figures):
        # The manuscript assembler appends these labels to the experiments section.
        labels[figure_label(i)].append(("@figures", i+1))
        name = figure.get("path") or figure.get("image_path") or figure.get("name")
        if name:
            names.add(Path(name).stem)
            names.add(f"fig{i}")
    for section, number, _, _, visible in parts:
        for match in REF.finditer(visible):
            for label in match[1].split(","):
                label = label.strip()
                if label not in labels:
                    yield {"section": section, "paragraph": number, "type": "cross_reference",
                           "evidence": {"label": label, "reason": "missing_label"},
                           "suggestion": f"恢复标签 {label} 或修正指向它的交叉引用。"}
        for match in GRAPHIC.finditer(visible):
            if Path(match[1]).stem not in names:
                yield {"section": section, "paragraph": number, "type": "cross_reference",
                       "evidence": {"file": match[1], "reason": "missing_figure"},
                       "suggestion": "补齐图像文件并检查图注与正文引用。"}
    for label, locations in labels.items():
        for section, number in locations[1:]:
            yield {"section": section, "paragraph": number, "type": "cross_reference",
                   "evidence": {"label": label, "reason": "duplicate_label"},
                   "suggestion": f"修正重复标签 {label}，确认正文指向正确的图表或章节。"}


def _automatic(original, issues):
    """Apply non-overlapping edits from right to left, only to the exact inspected span."""
    pending, edits = [], []
    for issue in issues:
        start, end = issue.get("start"), issue.get("end")
        if (not issue.get("replacement") or not isinstance(start, int) or not isinstance(end, int)
                or not 0 <= start < end <= len(original) or issue.get("actual") != original[start:end]):
            pending.append(issue)
        else:
            edits.append(issue)
    revised, boundary = original, len(original)
    for issue in sorted(edits, key=lambda item: item["start"], reverse=True):
        if issue["end"] > boundary:
            pending.append(issue)
            continue
        revised = revised[:issue["start"]] + issue["replacement"] + revised[issue["end"]:]
        boundary = issue["start"]
    return revised, pending


def _valid_revision(original, candidate):
    # Reject attempts to hide a failed check by dropping a citation or its target.
    if not isinstance(candidate, str) or not candidate.strip() or re.search(r"\n\s*\n", candidate):
        return False
    old, new = active(original), active(candidate)
    if not new.strip() or re.search(r"\\(?:section|chapter|documentclass|input)\b", new):
        return False
    def counts(text):
        return (sum(len(keys.split(",")) for keys in CITE.findall(text)),
                len(_NUMBER.findall(CITE.sub("", REF.sub("", LABEL.sub("", text))))))
    return (all(a >= b for a, b in zip(counts(new), counts(old)))
            and len(REF.findall(new)) >= len(REF.findall(old))
            and len(LABEL.findall(new)) >= len(LABEL.findall(old))
            and len(GRAPHIC.findall(new)) >= len(GRAPHIC.findall(old)))


class FactCheckAgent:
    def __init__(self, library=None, max_revisions=2, *, approvals=()):
        if type(max_revisions) is not int or max_revisions < 0:
            raise ValueError("max_revisions must be a non-negative integer.")
        self.library = library
        self.max_revisions = max_revisions
        self.approvals = tuple(approvals)

    def review(self, sections, experimental_log, *, citations=None, figures=(), review=None, audit=None,
               constraints=(), title="", measurements=None):
        parts = list(paragraphs(sections))
        blocks = {(s, n): text for s, n, _, text, _ in parts}
        checks = measurements or Measurements(experimental_log)
        if measurements is None:
            checks.bind_figures(figures)
        issues = list(layout_issues(sections, constraints, experimental_log, title))
        for mismatch in checks.check_text(title):
            if mismatch["evidence"]["unit"]:
                issues.append({"type": "title", "section": "@title", "paragraph": 0,
                               "evidence": mismatch["evidence"], "suggestion": "标题中的数值与日志不符。"})
        for section, number, _, _, visible in parts:
            issues.extend({"section": section, "paragraph": number, **issue}
                          for issue in checks.check_text(visible))
        issues.extend(_citations(self.library, sections, citations, self.approvals, blocks, audit))
        issues.extend(_references(parts, figures))
        for number, figure in enumerate(figures, 1):
            for conflict in checks.check_figure(figure, label=figure_label(number-1)):
                suggestion = "按实验日志核对图注、系列名称与数据点，重新生成受影响的图。"
                if conflict.get("field") == "chart" and "found" in conflict:
                    point = f"图 {number} · {conflict['label']} · {conflict['series']}"
                    if conflict.get("reason") == "ambiguous_cell":
                        suggestion = f"{point} 的实验记录互相冲突，请人工核对。"
                    elif conflict.get("expected") is not None:
                        suggestion = f"{point} 图中为 {conflict['found']}，日志为 {conflict['expected']}，请核对。"
                issues.append({"section": "@figures", "paragraph": number, "type": "figure",
                               "evidence": conflict, "suggestion": suggestion})
        issues.extend(_normalize_review(blocks, review))
        for item in issues:
            block = blocks.get((item["section"], item["paragraph"]))
            if block is not None:
                item["paragraph_version"] = digest(block)
        return issues

    def revise(self, sections, experimental_log, *, citations=None, figures=(), issues=None,
               round_no=0, rewrite=None, review=None, recheck=None):
        """Run one bounded round. The caller checkpoints previous and the returned sections."""
        if type(round_no) is not int or round_no < 0:
            raise ValueError("round_no must be a non-negative integer.")
        if issues is None:
            issues = self.review(sections, experimental_log, citations=citations, figures=figures, review=review)
        previous = dict(sections)
        revised = dict(sections)
        changed = []
        rejected = []
        by_location = defaultdict(list)
        for issue in issues:
            by_location[issue["section"], issue["paragraph"]].append(issue)
        if round_no >= self.max_revisions:
            return {"previous": previous, "sections": revised, "changed": [], "issues": issues,
                    "status": "needs_human" if issues else "verified", "round": round_no}
        # Original offsets stay valid when replacing later paragraphs first.
        for section, number, start, original, _ in reversed(list(paragraphs(sections))):
            current = by_location.get((section, number))
            if not current:
                continue
            if any(item.get("paragraph_version", digest(original)) != digest(original) for item in current):
                rejected.append({"section": section, "paragraph": number, "type": "stale_revision",
                                 "evidence": "paragraph_version", "suggestion": "原段落已变更，请重新审稿。"})
                continue
            candidate, unresolved = _automatic(original, current)
            if unresolved and rewrite:
                proposal = rewrite(section, number, candidate, unresolved)
                if _valid_revision(candidate, proposal):
                    candidate = proposal
                else:
                    rejected.append({"section": section, "paragraph": number, "type": "invalid_revision",
                                     "evidence": "paragraph_boundary_or_reference",
                                     "suggestion": "改写须保留原段落边界和文献、图表引用。"})
            if candidate != original:
                revised[section] = revised[section][:start] + candidate + revised[section][start+len(original):]
                changed.append({"section": section, "paragraph": number,
                                "before": digest(original), "after": digest(candidate)})
        # Recheck the whole manuscript, including abstract, conclusion and references.
        followup = recheck(revised) if recheck else None
        remaining = self.review(revised, experimental_log, citations=citations, figures=figures, review=followup)
        if not recheck:
            remaining.extend(item for item in issues if item.get("source") == "review")
        remaining.extend(rejected)
        status = "verified"
        if remaining:
            manual = rejected or any((item["section"] not in sections or not item["paragraph"])
                                     for item in remaining)
            status = "needs_human" if manual or round_no+1 >= self.max_revisions else "needs_revision"
        return {"sections": revised, "previous": previous, "issues": remaining,
                "changed": list(reversed(changed)), "round": round_no+1, "status": status}
