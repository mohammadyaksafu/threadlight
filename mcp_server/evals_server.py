"""threadlight-evals-mcp: the committed evaluation reports (evals/reports/*.json), read-only, no login.

    python -m mcp_server.evals_server                 # stdio
    python -m mcp_server.evals_server --sse           # SSE on :8003/sse
    python -m mcp_server.evals_server --http          # streamable HTTP on :8003/mcp

Our rule is that every number in the docs and the submission must match a measured number in evals/reports/.
This server lets a judge or an agent check that directly: list the reports, read one, pull a single metric by a
dotted path, compare one metric across dates, and check a claimed value against the measured one (no rounding up).
It reads only evals/reports/*.json and writes nothing.
"""

import argparse
import json
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

REPORTS = Path(__file__).resolve().parent.parent / "evals" / "reports"
NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-([a-z0-9-]+))?\.json$")

mcp = FastMCP(
    "threadlight-evals",
    instructions="Read-only access to ThreadLight's committed evaluation reports. All numbers come from synthetic "
                 "labelled sets; quote each report's 'note' with any number. Never round a metric up.",
    host="127.0.0.1", port=8003, streamable_http_path="/mcp",
)


def _index() -> list[dict]:
    out = []
    for p in sorted(REPORTS.glob("*.json")):
        m = NAME.match(p.name)
        if not m:
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        out.append({"report": p.stem, "date": m.group(1), "kind": d.get("kind") or m.group(2) or "summary",
                    "note": d.get("note")})
    return out


def _load(report: str) -> dict:
    p = (REPORTS / (report + ".json")).resolve()
    if p.parent != REPORTS.resolve() or not NAME.match(p.name) or not p.exists():
        raise ValueError("Unknown report %r; call list_reports" % report)
    return json.loads(p.read_text(encoding="utf-8"))


def _get(d, path: str):
    cur = d
    for part in path.split("."):
        if isinstance(cur, list) and part.isdigit():
            cur = cur[int(part)]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise ValueError("Path %r not found (stopped at %r)" % (path, part))
    return cur


@mcp.tool()
def list_reports(kind: str | None = None) -> list[dict]:
    """Every committed report with its date, kind (extraction, rag, graph_rag, draft, pii, lakehouse, summary) and caveat note."""
    return [r for r in _index() if not kind or r["kind"] == kind]


@mcp.tool()
def get_report(report: str, max_chars: int = 20000) -> dict:
    """One report by name (e.g. 2026-10-31-rag). Long reports are truncated to max_chars of JSON."""
    text = json.dumps(_load(report), ensure_ascii=False, default=str)
    return {"report": report, "truncated": len(text) > max_chars, "json": text[:max_chars]}


@mcp.tool()
def get_metric(report: str, path: str) -> dict:
    """A single value by dotted path, e.g. report=2026-10-31-rag, path=results.vector.recall_at_5."""
    return {"report": report, "path": path, "value": _get(_load(report), path)}


@mcp.tool()
def compare_metric(kind: str, path: str) -> list[dict]:
    """The same dotted path across every report of one kind, oldest first (missing values are reported as such)."""
    out = []
    for r in _index():
        if r["kind"] != kind:
            continue
        try:
            out.append({"report": r["report"], "value": _get(_load(r["report"]), path)})
        except (ValueError, IndexError):
            out.append({"report": r["report"], "value": None, "missing": True})
    return out


@mcp.tool()
def check_claim(report: str, path: str, claimed: float) -> dict:
    """Is a claimed number supported? ok only if the claim is not higher than the measured value (no rounding up).
    Rates may be claimed as a fraction (0.83) or a percentage (83)."""
    measured = _get(_load(report), path)
    if not isinstance(measured, (int, float)) or isinstance(measured, bool):
        raise ValueError("Value at %r is not a number: %r" % (path, measured))
    value = claimed / 100 if 0 <= measured <= 1 and claimed > 1 else claimed
    return {"report": report, "path": path, "measured": measured, "claimed": claimed,
            "ok": value <= measured + 1e-9, "overclaim_by": round(max(0.0, value - measured), 6)}


@mcp.resource("evals://index")
def index_resource() -> str:
    """The report index as JSON."""
    return json.dumps(_index(), ensure_ascii=False)


@mcp.resource("evals://report/{report}")
def report_resource(report: str) -> str:
    """One full report as JSON."""
    return json.dumps(_load(report), ensure_ascii=False, default=str)


@mcp.prompt()
def audit_claims(text: str) -> str:
    """Check every number in a piece of text (a README, a pitch) against the reports."""
    return ("For each number in the text below, find the report and metric it refers to with list_reports and "
            "get_metric, then call check_claim. List each claim as supported, overclaimed (with the measured value) "
            "or unsourced, and quote the report's note for any synthetic-data caveat.\n\n" + text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true")
    ap.add_argument("--sse", action="store_true")
    ap.add_argument("--port", type=int, default=8003)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--path", default="/mcp")
    args = ap.parse_args()
    mcp.settings.host, mcp.settings.port, mcp.settings.streamable_http_path = args.host, args.port, args.path
    if args.host not in ("127.0.0.1", "localhost"):
        mcp.settings.transport_security = None
    mcp.run("streamable-http" if args.http else "sse" if args.sse else "stdio")
