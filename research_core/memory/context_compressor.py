"""Protect constraints, logs and citations before trimming optional history."""

import re


class ContextOverflow(ValueError):
    def __init__(self, required, budget):
        self.required, self.budget = required, budget
        super().__init__(f"Protected context requires {required} tokens, budget is {budget}.")


# Keep the entire line, including the measurement name, units and qualifiers.
_CRITICAL = re.compile(
    r"\d|\\(?:cite\w*|ref)\b|(?:\b(?:evidence|constraint|requirement|citation|"
    r"approval|approved|rejected|must|never|only|forbidden|doi|arxiv)s?\b)|"
    r"(?:evidence|approval|constraint|cite|paper)_?(?:id|key|status|decision|text)|"
    r"约束|审批|批准|驳回|通过|同意|证据|引用|禁止|不得|必须|仅限|只用|要求",
    re.I,
)

# A message index, year or file revision alone is not an experimental result.
# Never use this heuristic to trim the original log or the current goal.
_FACT = re.compile(
    r"\\(?:cite\w*|ref)\b|\b(?:evidence|constraint|requirement|citation|approval|"
    r"approved|rejected|must|never|forbidden|doi|arxiv|do not|keep|retain|required)s?\b|"
    r"(?:evidence|approval|constraint|cite|paper)_?(?:id|key|status|decision|text)|"
    r"约束|要求|审批|批准|驳回|已通过|已确认|同意|证据|引用|禁止|不得|必须|仅限|只用|不要|保留|"
    r"\d\s*(?:%|％|ms\b|fps\b|GB\b|MB\b|毫秒|秒|轮次|倍)|"
    r"(?:实验|准确率|召回|指标|精度|延迟|误差|样本量|批量|得分|阈值|学习率|耗时|"
    r"\b(?:accuracy|precision|recall|loss|auc|f1|score|latency|batch|threshold|baseline|"
    r"lr|metric|result|epoch|BLEU|ROUGE|IoU|seed)s?\b).{0,48}\d|"
    r"\b(?:[A-Z][\w.-]*)\s*[=±]\s*[-+]?\d|[±≤≥]\s*\d",
    re.I,
)

# Hard pins require an explicit instruction, reference, decision or measurement.
# Less specific mentions of metrics are preferred over ordinary chat, but can be
# displaced by newer facts rather than exhausting the entire window.
_PIN = re.compile(
    r"\\(?:cite\w*|ref)\b|\b(?:evidence|approval|constraint|citation)[_-]?(?:id|key|status|decision)\b|"
    r"\b(?:must|never|forbidden|do not|approved|rejected|doi|arxiv)\b|"
    r"约束|要求|审批|批准|驳回|已确认|证据|引用|禁止|不得|必须|仅限|只用|不要|"
    r"\d\s*(?:%|％|ms\b|fps\b|GB\b|MB\b|毫秒|秒|倍)|"
    r"(?:准确率|召回率|精度|延迟|误差|样本量|得分|阈值|学习率|耗时|"
    r"\b(?:accuracy|precision|recall|loss|auc|f1|latency|batch|lr|BLEU|ROUGE|IoU|seed)\b)"
    r"\s*(?:为|是|达到|is|was|[=:：±<>≤≥])?\s*[-+]?\d|[±≤≥]\s*\d",
    re.I,
)


def compress(rows, *, count, byte_bound, budget):
    required, optional = [], []
    seen = set()
    # Deduplicate from newest to oldest while retaining the last occurrence.
    for i in range(len(rows) - 1, -1, -1):
        label, value = rows[i]
        line = f"[{label}] {value}"
        if label.startswith("history") and line in seen:
            continue
        seen.add(line)
        field = re.sub(r"\[\d+\]", "", label).replace("_", ".")
        if label.startswith("history"):
            protected = label.startswith("history.system") or _PIN.search(value)
        else:
            protected = (
                _CRITICAL.search(field)
                or _CRITICAL.search(value)
                or label.startswith(("private", "shared.goal", "shared.experimental_log"))
            )
        if protected:
            required.append((i, line))
        else:
            optional.append((i, line))

    selected = dict(required)

    def render():
        return "\n".join(selected[i] for i in sorted(selected))

    minimum = count(render())
    if minimum > budget:
        raise ContextOverflow(minimum, budget)
    # Reserve the newest user instruction and most recent reply before older chat.
    newest_user = max((i for i, (label, _) in enumerate(rows) if label == "history.user"), default=-1)

    def priority(row):
        i, line = row
        if not line.startswith("[history"):
            return 0, i
        if i == newest_user or i == len(rows) - 1:
            return -1, i
        return (1 if _FACT.search(line) else 2), -i

    optional.sort(key=priority)
    used = minimum
    for i, line in optional:
        if byte_bound:
            amount = count(line) + int(bool(selected))
            if used + amount > budget:
                continue
            used += amount
        selected[i] = line
        if not byte_bound and count(render()) > budget:
            del selected[i]
    output = render()
    return {
        "text": output,
        "tokens": count(output),
        "budget": budget,
        "dropped": len(rows) - len(selected),
        "protected": len(required),
        "protected_units": minimum,
    }
