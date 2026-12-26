"""threadlight-evals-mcp, threadlight-dataset-mcp and threadlight-lakehouse-mcp over in-memory client sessions."""

import asyncio
import json
import os
from pathlib import Path

import pytest


def _session(module, fn):
    from mcp.shared.memory import create_connected_server_and_client_session

    async def go():
        async with create_connected_server_and_client_session(module.mcp._mcp_server) as session:
            return await fn(session)

    return asyncio.run(go())


def _json(res):
    assert not res.isError, res.content[0].text
    sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict) and set(sc) == {"result"}:  # list results are wrapped by FastMCP
        return sc["result"]
    return json.loads(res.content[0].text)


def _tools(module):
    async def fn(s):
        return {t.name for t in (await s.list_tools()).tools}
    return _session(module, fn)


def test_evals_server():
    from mcp_server import evals_server as m

    assert _tools(m) == {"list_reports", "get_report", "get_metric", "compare_metric", "check_claim"}

    async def fn(s):
        reports = await s.call_tool("list_reports", {"kind": "rag"})
        metric = await s.call_tool("get_metric", {"report": "2026-10-31-rag", "path": "results.vector.recall_at_5"})
        over = await s.call_tool("check_claim", {"report": "2026-10-31-rag", "path": "results.vector.recall_at_5", "claimed": 101})
        escape = await s.call_tool("get_report", {"report": "../../.env"})
        return reports, metric, over, escape

    reports, metric, over, escape = _session(m, fn)
    assert "2026-10-31-rag" in [r["report"] for r in _json(reports)]
    assert _json(metric)["value"] == 1.0
    assert _json(over)["ok"] is False
    assert escape.isError  # only evals/reports/*.json can be read


def test_dataset_server():
    from mcp_server import dataset_server as m

    assert _tools(m) == {"dataset_stats", "list_documents", "get_ground_truth", "score_prediction", "get_fewshot"}

    async def fn(s):
        stats = await s.call_tool("dataset_stats", {})
        truth = await s.call_tool("get_ground_truth", {"doc_id": "D1"})
        good = await s.call_tool("score_prediction", {"doc_id": "D1", "predicted": {
            "type": "fire_certificate", "ref": "fc-2025-0417", "entity": "Sample Apparel Limited",
            "issued": "2025-11-11", "valid_until": "2026-11-10"}})
        bad = await s.call_tool("score_prediction", {"doc_id": "D1", "predicted": {"ref": "FC-2025-0417", "valid_until": "2027-11-10"}})
        return stats, truth, good, bad

    stats, truth, good, bad = _session(m, fn)
    assert _json(stats)["documents"] == 60
    assert _json(truth)["fields"]["ref"]["value"] == "FC-2025-0417"
    assert _json(good)["all_correct"] is True
    assert _json(bad)["all_correct"] is False


@pytest.mark.skipif(not Path(os.environ.get("LAKEHOUSE_ROOT", "var/lakehouse"), "llm_calls").exists(),
                    reason="no lakehouse export on this machine (run backend.services.lakehouse first)")
def test_lakehouse_server():
    from mcp_server import lakehouse_server as m

    assert _tools(m) == {"list_tables", "table_schema", "table_history", "list_queries", "run_query", "time_travel_count"}

    async def fn(s):
        tables = await s.call_tool("list_tables", {})
        q = await s.call_tool("run_query", {"name": "tokens_by_model"})
        sql = await s.call_tool("run_query", {"name": "DROP TABLE llm_calls"})
        return tables, q, sql

    tables, q, sql = _session(m, fn)
    assert any(t["table"] == "llm_calls" and t["present"] for t in _json(tables))
    assert q.isError is False
    assert sql.isError  # only named queries run
