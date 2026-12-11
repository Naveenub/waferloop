import pytest
from fab_analytics import copilots

from mcp_knowledge import server
from mcp_knowledge.policy import POLICY, pinned_agent, pinned_authorizer
from mcp_knowledge.tools import TOOL_SCHEMAS, KnowledgeServices, dispatch

ALLOW = {"authorize": lambda *_: True}
DOC = "# Clean\nwet clean etch chamber every 500 wafers\n# Recipe\nanneal at 400 C for 30 min\n"


def _svc() -> KnowledgeServices:
    return KnowledgeServices(index=copilots.SopIndex(copilots.chunk_markdown("S.md", DOC)))


def test_default_policy_denies_every_tool():
    for tool, schema in TOOL_SCHEMAS.items():
        with pytest.raises(PermissionError):
            dispatch(_svc(), "sop_copilot", tool, dict.fromkeys(schema))


def test_bad_args_and_unknown_tool():
    with pytest.raises(ValueError):
        dispatch(_svc(), "a", "knowledge_search", {}, **ALLOW)
    with pytest.raises(ValueError):
        dispatch(_svc(), "a", "knowledge_search", {"question": "  "}, **ALLOW)
    with pytest.raises(ValueError):
        dispatch(_svc(), "a", "knowledge_search", {"question": "x" * 5000}, **ALLOW)
    with pytest.raises(KeyError):
        dispatch(_svc(), "a", "write_sop", {}, **ALLOW)


def test_answer_is_cited_and_unrelated_question_is_refused():
    ok = dispatch(_svc(), "a", "knowledge_search", {"question": "etch chamber wet clean"}, **ALLOW)
    assert not ok["refused"] and ok["citations"][0]["doc_id"] == "S.md"
    no = dispatch(_svc(), "a", "knowledge_search", {"question": "quarterly tax filing"}, **ALLOW)
    assert no["refused"] and no["citations"] == []


def test_empty_index_is_an_error_not_an_answer():
    with pytest.raises(RuntimeError):
        dispatch(KnowledgeServices(), "a", "knowledge_search", {"question": "q"}, **ALLOW)


def test_pinned_identity():
    assert pinned_agent({"WL_MCP_AGENT": "sop_copilot"}) == "sop_copilot"
    for env in ({}, {"WL_MCP_AGENT": " "}, {"WL_MCP_AGENT": "root"}):
        with pytest.raises(RuntimeError):
            pinned_agent(env)
    authorize = pinned_authorizer("sop_copilot")
    assert authorize("sop_copilot", "knowledge_search", {})
    assert not authorize("fab_analyst", "knowledge_search", {})  # claim differs from the pin
    assert not authorize("sop_copilot", "spc_evaluate", {})  # tool not in the agent's list
    assert set(POLICY) == {"sop_copilot"}


def test_server_refuses_to_start_on_empty_index(tmp_path):
    with pytest.raises(RuntimeError):
        server.load_index(None)
    with pytest.raises(RuntimeError):
        server.load_index(str(tmp_path))  # no documents
    (tmp_path / "a.md").write_text(DOC)
    idx = server.load_index(str(tmp_path))
    assert not idx.answer("etch chamber wet clean").refused
