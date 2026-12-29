from engramvault.search.eval import evaluate_retrieval, score_results


def test_recall_hit_rate_duplicates_and_units():
    rows = [
        {"id": "a1", "conversation_id": "a", "chunk_text": "needle"},
        {"id": "a2", "conversation_id": "a", "chunk_text": "needle"},
        {"id": "c1", "conversation_id": "c", "chunk_text": "other"},
        {"id": "b1", "conversation_id": "b", "chunk_text": "other"},
    ]
    score = score_results(rows, {"expected_conversation_ids": ["a", "b"]}, (1, 2, 3))
    assert score["hit_rate@1"] == 1
    assert score["recall@1"] == score["recall@2"] == 0.5
    assert score["recall@3"] == 1
    assert score["results_count"] == 3
    assert score_results(rows, {"expected_chunk_ids": ["a2"]}, (1, 2))["recall@2"] == 1
    assert score_results(rows, {"expected_chunk_ids": ["missing"]}, (1,))["recall@1"] == 0
    assert score_results(rows, {"expected_substrings": ["needle"]}, (1,))["recall@1"] is None
    assert score_results([], {"expected_chunk_ids": []}, (1,))["hit_rate@1"] == 0


def test_empty_report(tmp_path):
    from engramvault.db.engine import Database

    report = evaluate_retrieval(Database(tmp_path / "empty.db"), [])
    assert report["modes"]["bm25"]["recall@5"] is None
    assert report["modes"]["bm25"]["hit_rate@5"] is None
    assert report["modes"]["bm25"]["mrr"] is None


def test_legacy_null_and_explicit_precedence():
    import pytest

    rows = [{"id": "a", "chunk_text": "needle"}]
    assert score_results(rows, {"expected_substrings": None}, (1,))["recall@1"] is None
    assert (
        score_results(rows, {"expected_chunk_ids": ["b"], "expected_substrings": ["needle"]}, (1,))[
            "hit_rate@1"
        ]
        == 0
    )
    with pytest.raises(ValueError):
        score_results(rows, {"expected_chunk_ids": "a"}, (1,))
