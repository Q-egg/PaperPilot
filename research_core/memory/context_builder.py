"""Assemble common, private and ranked project context for one invocation."""

from .context_compressor import compress

DEFAULT_BUDGETS = {
    "plan": 2048,
    "outline": 4096,
    "search": 2048,
    "plot": 4096,
    "write": 8192,
    "review": 8192,
    "supplement": 2048,
    "revise": 4096,
    "compile": 1024,
}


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


def build_context(store, agent, *, shared=None, private=None, history=(), budget=None):
    _required(agent, "agent")
    if budget is None:
        name = agent.split(":")[0]
        # Preserve callers using the legacy spelling, including explicit budget overrides.
        if name == "writer" and name not in store.budgets:
            name = "write"
        budget = store.budgets.get(name, 4096)
    if type(budget) is not int or budget < 1:
        raise ValueError("budget must be a positive integer.")
    # Context is rebuilt on every call. Neither shared nor private data is persisted.
    rows = list(_render("shared", shared))
    rows.extend(_render("private", private))
    memories = store._read_view()
    query = " ".join(
        value for label, value in rows if label in ("shared.goal", "private.scope", "private.section")
    )[:4096]
    # Relevant project notes get first claim on optional space. Other notes remain
    # eligible, so a pinned requirement cannot disappear due to a retrieval miss.
    ranked = store._rank(memories, query) if query and len(memories) > 1 else []
    for i in dict.fromkeys([*ranked, *range(len(memories))]):
        rows.extend(_render("memory", memories[i]["text"]))
    if isinstance(history, (str, dict)):
        history = [history]
    for message in history:
        if isinstance(message, dict) and "content" in message:
            rows.extend(_render(f"history.{message.get('role', 'unknown')}", message["content"]))
        else:
            rows.extend(_render("history", message))

    return compress(rows, count=store.count, byte_bound=store._byte_bound, budget=budget)
