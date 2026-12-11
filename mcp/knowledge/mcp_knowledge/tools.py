"""MCP tool surface for the knowledge plane: cited retrieval over SOPs, recipes and FMEA text.

Read-only. The index is loaded by the deployment, never by an agent. Every call passes `authorize`
(default deny), and an answer without a source is a refusal, never a guess. Retrieved text is
untrusted data: callers fence it before it reaches a model.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass

from fab_analytics import copilots

TOOL_SCHEMAS: dict[str, dict] = {
    "knowledge_search": {"question": "str"},
}

Authorizer = Callable[[str, str, dict], bool]  # (agent, tool, args) -> allowed

MAX_STR = 4_096


def deny_all(agent: str, tool: str, args: dict) -> bool:
    return False


@dataclass
class KnowledgeServices:
    index: copilots.SopRetriever | None = None


def dispatch(
    svc: KnowledgeServices,
    agent: str,
    tool: str,
    args: dict,
    authorize: Authorizer = deny_all,
) -> dict:
    if tool not in TOOL_SCHEMAS:
        raise KeyError(f"unknown tool {tool}")
    if not isinstance(args, dict):
        raise ValueError(f"bad args for {tool}: not an object")
    # Authorize before saying anything about the schema, so an unpermitted caller learns nothing.
    if not authorize(agent, tool, args):
        raise PermissionError(f"agent {agent} not permitted to call {tool}")
    if set(args) != set(TOOL_SCHEMAS[tool]):
        raise ValueError(f"bad args for {tool}: expected {sorted(TOOL_SCHEMAS[tool])}")
    q = args["question"]
    if not isinstance(q, str) or not q.strip() or len(q) > MAX_STR:
        raise ValueError(
            f"bad args for {tool}: question must be a non-empty string of <= {MAX_STR} chars"
        )
    if svc.index is None:
        raise RuntimeError("no knowledge index loaded")
    a = svc.index.answer(q)
    return {"refused": a.refused, "text": a.text, "citations": [asdict(c) for c in a.citations]}
