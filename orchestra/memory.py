"""Project-scoped memories and loss-aware prompt assembly with per-node limits."""
from contextlib import contextmanager
from contextvars import ContextVar
import math
import re
import time
import uuid

from ._quality import ProjectStore, norm
from ._retrieval import HybridIndex, expand
from .checkpoint import digest

# Immutable, scoped to a single run (including asyncio.to_thread workers).
# Checkpoints only need the version, never an archive of deleted memories.
_READ_VIEW = ContextVar("paperpilot_memory_view", default=None)


class ContextOverflow(ValueError):
    def __init__(self, required, budget):
        self.required, self.budget = required, budget
        super().__init__(f"Protected context requires {required} tokens, budget is {budget}.")


DEFAULT_BUDGETS = {
    "plan": 2048, "outline": 4096, "search": 2048, "plot": 4096,
    "write": 8192, "writer": 8192, "review": 8192, "supplement": 2048,
    "revise": 4096, "compile": 1024,
}
# Keep the entire line, including the measurement name, units and qualifiers.
_CRITICAL = re.compile(
    r"\d|\\(?:cite\w*|ref)\b|(?:\b(?:evidence|constraint|requirement|citation|"
    r"approval|approved|rejected|must|never|only|forbidden|doi|arxiv)s?\b)|"
    r"(?:evidence|approval|constraint|cite|paper)_?(?:id|key|status|decision|text)|"
    r"约束|审批|批准|驳回|通过|同意|证据|引用|禁止|不得|必须|仅限|只用|要求", re.I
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
    r"\b(?:[A-Z][\w.-]*)\s*[=±]\s*[-+]?\d|[±≤≥]\s*\d", re.I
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
    r"\s*(?:为|是|达到|is|was|[=:：±<>≤≥])?\s*[-+]?\d|[±≤≥]\s*\d", re.I
)


def _render(label, data):
    if data is None:
        return
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _render(f"{label}.{key}", value)
    elif isinstance(data, (list, tuple)):
        for index, value in enumerate(data, 1):
            yield from _render(f"{label}[{index}]", value)
    elif label == "private" or label.startswith(("private.", "shared.goal", "shared.experimental_log")):
        # Keep LaTeX paragraph boundaries, table headers and the sequence of chart values.
        if str(data).strip():
            yield label, str(data)
    else:
        for line in str(data).splitlines():
            if line.strip():
                yield label, line.strip()


def _required(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value


class MemoryStore(ProjectStore):
    def __init__(self, root, user, project, *, clock=time.time, token_counter=None, budgets=None):
        super().__init__(root, user, project)
        self._configure(clock, token_counter, budgets)
        self._init_schema()

    def _configure(self, clock, token_counter, budgets):
        self.clock = clock
        # UTF-8 byte count is a conservative bound for ordinary byte-level BPE.
        # Production callers may supply the target model's tokenizer instead.
        self._byte_bound = token_counter is None
        self.count = token_counter or (lambda text: len(text.encode("utf-8")))
        self.budgets = {**DEFAULT_BUDGETS, **(budgets or {})}

    def _init_schema(self):
        with self.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS memories (
                key TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT NOT NULL,
                source_version TEXT, version INTEGER NOT NULL, updated_at REAL NOT NULL,
                expires_at REAL, invalidated INTEGER NOT NULL DEFAULT 0)""")

    def _entry(self, row):
        entry = dict(row)
        entry["invalidated"] = bool(entry["invalidated"])
        end = entry["expires_at"]
        entry["active"] = not entry["invalidated"] and (end is None or end > self.clock())
        return entry

    def remember(self, text, source, *, key=None, expires_at=None, source_version=None):
        key = uuid.uuid4().hex if key is None else _required(key, "key")
        _required(text, "text")
        _required(source, "source")
        if expires_at is not None and not math.isfinite(expires_at):
            raise ValueError("expires_at must be a finite timestamp.")
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM memories WHERE key=?", (key,)).fetchone():
                raise ValueError("Memory key exists. Use correct() with its current version.")
            db.execute("""INSERT INTO memories
                (key, text, source, source_version, version, updated_at, expires_at)
                VALUES(?,?,?,?,1,?,?)""",
                       (key, text, source, source_version, self.clock(), expires_at))
            return self._entry(db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone())

    def list(self, *, include_inactive=False):
        with self.connect() as db:
            return self._entries(db, include_inactive)

    def _entries(self, db, include_inactive=False):
        rows = db.execute("SELECT * FROM memories ORDER BY updated_at DESC, key")
        return [entry for entry in map(self._entry, rows) if include_inactive or entry["active"]]

    @contextmanager
    def snapshot(self):
        entries = self.list()
        version = digest(entries)
        token = _READ_VIEW.set((self.path.resolve(), tuple(tuple(row.items()) for row in entries)))
        try:
            yield version
        finally:
            _READ_VIEW.reset(token)

    @contextmanager
    def publication(self, version):
        # Serialize the last version check and checkpoint publication with edits.
        with self.connect(write=True) as db:
            yield digest(self._entries(db)) == version

    def _read_view(self):
        view = _READ_VIEW.get()
        if view and view[0] == self.path.resolve():
            return [dict(row) for row in view[1]]
        return self.list()

    @staticmethod
    def _rank(rows, query):
        passages = [dict(text=row["text"], title="", section="", page=1,
                         ordinal=i, doc_id=str(i)) for i, row in enumerate(rows)]
        index = HybridIndex(passages)
        # Exact substrings (including one-character queries) precede expanded matches.
        order = dict.fromkeys(i for i, row in enumerate(rows) if norm(query) in norm(row["text"]))
        for phrase in dict.fromkeys([query, expand(query)]):
            for hit in index.rank(phrase):
                order.setdefault(hit["ordinal"], None)
        return list(order)

    def search(self, query, limit=5):
        if not query.strip() or limit <= 0:
            return []
        rows = self._read_view()
        return [rows[i] for i in self._rank(rows, query)[:limit]]

    def correct(self, key, text, source, *, expected_version=None, source_version=None):
        _required(text, "text")
        _required(source, "source")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            if expected_version is not None and expected_version != row["version"]:
                raise ValueError("Stale memory version.")
            if source_version is None and row["source"] == source:
                source_version = row["source_version"]
            db.execute("""UPDATE memories SET text=?, source=?, source_version=?,
                version=version+1, updated_at=?, invalidated=0 WHERE key=?""",
                       (text, source, source_version, self.clock(), key))
            return self._entry(db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone())

    def invalidate(self, source, source_version):
        """Invalidate records whose source no longer has the recorded version."""
        with self.connect(write=True) as db:
            return db.execute("""UPDATE memories SET invalidated=1, version=version+1, updated_at=?
                WHERE source=? AND source_version IS NOT ? AND invalidated=0""",
                              (self.clock(), source, source_version)).rowcount

    def delete(self, key, *, expected_version=None):
        with self.connect(write=True) as db:
            if expected_version is None:
                result = db.execute("DELETE FROM memories WHERE key=?", (key,))
            else:
                result = db.execute("DELETE FROM memories WHERE key=? AND version=?",
                                    (key, expected_version))
            return bool(result.rowcount)

    def context(self, agent, *, shared=None, private=None, history=(), budget=None):
        _required(agent, "agent")
        if budget is None:
            budget = self.budgets.get(agent.split(":")[0], 4096)
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive integer.")
        # Context is rebuilt on every call. Neither shared nor private data is persisted.
        rows = list(_render("shared", shared))
        rows.extend(_render("private", private))
        memories = self._read_view()
        query = " ".join(value for label, value in rows
                         if label in ("shared.goal", "private.scope", "private.section"))[:4096]
        # Relevant project notes get first claim on optional space. Other notes remain
        # eligible, so a pinned requirement cannot disappear due to a retrieval miss.
        ranked = self._rank(memories, query) if query and len(memories) > 1 else []
        for i in dict.fromkeys([*ranked, *range(len(memories))]):
            rows.extend(_render("memory", memories[i]["text"]))
        if isinstance(history, (str, dict)):
            history = [history]
        for message in history:
            if isinstance(message, dict) and "content" in message:
                rows.extend(_render(f"history.{message.get('role', 'unknown')}", message["content"]))
            else:
                rows.extend(_render("history", message))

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
                protected = (_CRITICAL.search(field) or _CRITICAL.search(value)
                             or label.startswith(("private", "shared.goal", "shared.experimental_log")))
            if protected:
                required.append((i, line))
            else:
                optional.append((i, line))

        selected = dict(required)

        def render():
            return "\n".join(selected[i] for i in sorted(selected))

        minimum = self.count(render())
        if minimum > budget:
            raise ContextOverflow(minimum, budget)
        # Reserve the newest user instruction and most recent reply before older chat.
        newest_user = max((i for i, (label, _) in enumerate(rows)
                           if label == "history.user"), default=-1)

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
            if self._byte_bound:
                amount = self.count(line) + int(bool(selected))
                if used + amount > budget:
                    continue
                used += amount
            selected[i] = line
            if not self._byte_bound and self.count(render()) > budget:
                del selected[i]
        output = render()
        return {"text": output, "tokens": self.count(output), "budget": budget,
                "dropped": len(rows) - len(selected), "protected": len(required)}
