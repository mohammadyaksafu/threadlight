"""threadlight-lakehouse-mcp: read-only analytics over the Delta Lake tables, queried with DuckDB.

    LAKEHOUSE_ROOT=C:/tl-lakehouse python -m mcp_server.lakehouse_server          # stdio
    python -m mcp_server.lakehouse_server --http                                   # streamable HTTP on :8005/mcp

The lakehouse (backend/services/lakehouse.py) holds metadata-only snapshots of the model-call log, pipeline jobs,
documents, review queue and audit events: ids, types, statuses, counts and timings, never document text or user
data. This server exposes it to an agent: list tables, schemas and Delta versions, run the named analytics
queries, and read an older Delta version (time travel). There is no free-form SQL: only the named queries run, on
an in-memory DuckDB connection over Arrow tables, so nothing can be written back.
"""

import argparse
import os
from pathlib import Path

import duckdb
from deltalake import DeltaTable
from mcp.server.fastmcp import FastMCP

TABLES = ("llm_calls", "jobs", "documents", "review_items", "audit_events")

mcp = FastMCP(
    "threadlight-lakehouse",
    instructions="Read-only analytics over ThreadLight's Delta Lake snapshots (metadata only, synthetic demo tenant). "
                 "Use run_query with a named query; there is no free-form SQL.",
    host="127.0.0.1", port=8005, streamable_http_path="/mcp",
)


def _root() -> Path:
    return Path(os.environ.get("LAKEHOUSE_ROOT", "var/lakehouse"))


def _table(name: str, version: int | None = None) -> DeltaTable:
    if name not in TABLES:
        raise ValueError("Unknown table %r; tables: %s" % (name, ", ".join(TABLES)))
    path = str(_root() / name)
    if not DeltaTable.is_deltatable(path):
        raise ValueError("Table %s has no Delta data under %s" % (name, _root()))
    return DeltaTable(path, version=version)


def _queries() -> dict:
    from backend.services.lakehouse import QUERIES  # the batch job's own queries, so the numbers match its report
    return QUERIES


def _run(sql: str) -> list[dict]:
    con = duckdb.connect()
    for name in TABLES:
        path = str(_root() / name)
        if DeltaTable.is_deltatable(path):
            con.register(name, DeltaTable(path).to_pyarrow_table())
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [{c: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v)) for c, v in zip(cols, r)}
            for r in cur.fetchall()]


@mcp.tool()
def list_tables() -> list[dict]:
    """Each Delta table with its current version, row count and partition column."""
    out = []
    for name in TABLES:
        try:
            t = _table(name)
        except ValueError:
            out.append({"table": name, "present": False})
            continue
        out.append({"table": name, "present": True, "version": t.version(), "rows": t.to_pyarrow_table().num_rows,
                    "partitions": t.metadata().partition_columns})
    return out


@mcp.tool()
def table_schema(table: str) -> list[dict]:
    """Column names and Arrow types of one table."""
    return [{"column": f.name, "type": str(f.type)} for f in _table(table).schema().to_pyarrow()]


@mcp.tool()
def table_history(table: str, limit: int = 10) -> list[dict]:
    """Delta commit history (version, timestamp, operation): each export run is one versioned commit."""
    return [{"version": h.get("version"), "timestamp": h.get("timestamp"), "operation": h.get("operation")}
            for h in _table(table).history(limit)]


@mcp.tool()
def list_queries() -> dict:
    """The named analytics queries and their SQL."""
    return {k: " ".join(v.split()) for k, v in _queries().items()}


@mcp.tool()
def run_query(name: str) -> list[dict]:
    """Run one named query (tokens_by_model, calls_per_day, pipeline_seconds, documents_by_status, review_backlog,
    audit_actions, snapshots) on the latest snapshot."""
    q = _queries()
    if name not in q:
        raise ValueError("Unknown query %r; call list_queries" % name)
    return _run(q[name])


@mcp.tool()
def time_travel_count(table: str, version: int) -> dict:
    """Row count of a table at an older Delta version, next to the current one."""
    return {"table": table, "version": version, "rows_then": _table(table, version).to_pyarrow_table().num_rows,
            "current_version": _table(table).version(), "rows_now": _table(table).to_pyarrow_table().num_rows}


@mcp.prompt()
def ops_review() -> str:
    """A short operations review of model usage and the review backlog."""
    return ("Call list_tables, then run_query for tokens_by_model, pipeline_seconds and review_backlog. Summarise "
            "token use and cache-hit rate per model, average pipeline time, and the open review items. Say that the "
            "data is a metadata-only snapshot of the synthetic demo tenant.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true")
    ap.add_argument("--sse", action="store_true")
    ap.add_argument("--port", type=int, default=8005)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--path", default="/mcp")
    args = ap.parse_args()
    mcp.settings.host, mcp.settings.port, mcp.settings.streamable_http_path = args.host, args.port, args.path
    if args.host not in ("127.0.0.1", "localhost"):
        mcp.settings.transport_security = None
    mcp.run("streamable-http" if args.http else "sse" if args.sse else "stdio")
