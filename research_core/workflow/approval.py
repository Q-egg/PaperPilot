"""Gate immutable review payloads and invalidate approval tokens after edits."""

from research_core.common.hash_utils import digest

from .executor import Stop, log
from .versioning import impact


def require_approval(settings, state, point, payload):
    if point not in settings.approvals:
        return
    token = digest([point, payload])
    if token not in state["approved"].get(point, []):
        raise Stop("waiting", "等待人工审批", point, token)


def replace_inputs(state, inputs, note):
    change = impact(state, inputs)
    if change["diff"]:
        state["plan_version"] += 1
        state["inputs"] = inputs
        # Tokens hash actual reviewed content. Re-approval is necessary if a prior
        # draft is explicitly restored after another version was approved.
        if "outline" in change["nodes"]:
            state["approved"].clear()
        elif "search" in change["nodes"]:
            state["approved"].pop("evidence", None)
        if "compile" in change["nodes"]:
            state["approved"].pop("final", None)
            state["results"].pop("compile", None)
        if "review" in change["nodes"] and "review" in state["results"]:
            # Retain the checkpoint for recovery but never present its report as current.
            state["results"]["review"] = {"pending_recheck": True}
        log(state, "plan_updated", nodes=change["nodes"], diff=change["diff"], note=note)
    return change["diff"]
