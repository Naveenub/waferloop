import pytest

pytest.importorskip("qdrant_client")

from fab_analytics.sop_qdrant import HashEmbedder, QdrantSopIndex, connect  # noqa: E402

ETCH = """# Etch chamber seasoning
After a wet clean run the seasoning recipe SEASON-03 for 25 wafers before production lots.
# Chamber pressure alarm
If chamber pressure drifts above 20.5 mTorr stop the lot and call process engineering.
"""
LITHO = """# Litho overlay excursion
Overlay above 6 nm triggers a rework of the lot at the litho track.
"""


def _idx(tenant="fab1", client=None, **kw):
    return QdrantSopIndex(client or connect(":memory:"), HashEmbedder(), tenant, **kw)


def test_answers_with_citation_and_refuses_without_source():
    idx = _idx()
    idx.replace_doc("etch.md", ETCH)
    idx.replace_doc("litho.md", LITHO)
    a = idx.answer("what recipe do I run for chamber seasoning after a wet clean?")
    assert not a.refused and a.citations[0].doc_id == "etch.md"
    assert a.citations[0].section == "Etch chamber seasoning" and "SEASON-03" in a.text
    r = idx.answer("what is the cafeteria menu on friday")
    assert r.refused and r.citations == []


def test_empty_index_and_blank_question_refuse():
    idx = _idx()
    assert idx.answer("anything about etch").refused
    idx.replace_doc("etch.md", ETCH)
    assert idx.answer("   ").refused


def test_reingest_is_idempotent_and_drops_removed_sections():
    idx = _idx()
    idx.replace_doc("etch.md", ETCH)
    idx.replace_doc("etch.md", ETCH)
    assert idx.count() == 2
    idx.replace_doc("etch.md", "# Etch chamber seasoning\nRun SEASON-04 after a wet clean.\n")
    assert idx.count() == 1
    assert idx.answer("pressure drifts above 20.5 mTorr").refused
    assert "SEASON-04" in idx.answer("seasoning after a wet clean").text


def test_tenants_are_isolated_and_ids_validated():
    client = connect(":memory:")
    a, b = _idx("tenant_a", client), _idx("tenant_b", client)
    a.replace_doc("etch.md", ETCH)
    assert not a.answer("chamber seasoning wet clean").refused
    assert b.answer("chamber seasoning wet clean").refused
    assert a.collection != b.collection
    for bad in ("", "a/b", "x" * 65, "t;drop"):
        with pytest.raises(ValueError):
            _idx(bad, client)


def test_dimension_mismatch_is_rejected():
    client = connect(":memory:")
    _idx("t", client)
    with pytest.raises(ValueError, match="re-index"):
        QdrantSopIndex(client, HashEmbedder(dim=64), "t")


def test_reranker_only_reorders_hits_that_passed_the_gate():
    class Last:  # prefers the last candidate
        def score(self, q, texts):
            return list(range(len(texts)))

    idx = _idx(reranker=Last(), min_score=0.05)
    idx.replace_doc("etch.md", ETCH)
    plain = _idx(min_score=0.05)
    plain.replace_doc("etch.md", ETCH)
    q = "chamber seasoning wet clean pressure"
    top2 = plain.answer(q, k=2).citations
    assert [c.section for c in idx.answer(q, k=2).citations] == [c.section for c in top2][::-1]
    assert _idx(reranker=Last()).answer("cafeteria menu").refused


def test_satisfies_the_sop_tool_in_mcp_fab():
    from mcp_fab.tools import FabServices, dispatch

    idx = _idx()
    idx.replace_doc("etch.md", ETCH)
    svc = FabServices(sop_index=idx)
    ok = dispatch(svc, "a", "sop_search", {"question": "seasoning after wet clean"},
                  authorize=lambda *_: True)  # fmt: skip
    assert not ok["refused"] and ok["citations"][0]["doc_id"] == "etch.md"
