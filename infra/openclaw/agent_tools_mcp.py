"""The AutoETL agent tool surface, exposed to OpenClaw over MCP (design §7, §11 step 1).

OpenClaw spawns this file as a subprocess and speaks MCP (JSON-RPC over stdio) to it.
Every function below becomes a tool an OpenClaw agent can call, arriving namespaced as
`autoetl__read_sample`, `autoetl__list_masters`, etc.

Each tool is a thin proxy to the real FastAPI endpoint under
`backend/app/api/routes/agent_tools.py` — no business logic lives here. That keeps
design §2.1's invariant intact under this transport too: every agent action still
round-trips through FastAPI and lands in `events`, whether the caller is this MCP
process, `bridge.py`'s `direct` mode, or a test hitting the route directly.

`write_proposal` is here as one tool per task (`write_identify_proposal`, and later
`write_map_proposal` / `write_repair_proposal`) rather than one generic tool — an
earlier version of this file assumed the proposal shape was per-*call* dynamic and
needed a client-injected tool for it (the notebook's `emit` trick, forcing structured
output around the fact that OpenClaw's Gateway silently ignores `response_format`).
That assumption was wrong: the shape varies per *task*, not per call, and each task
gets exactly one OpenClaw agent — so a static MCP tool per task is the right fit, and
avoids mixing server-resolved MCP tools with a client-injected one in the same
request, which was tried and reliably hung the Gateway.

Each `write_*_proposal` tool takes loosely-typed arguments (plain `list[dict]` for
`alignment`, no shared Pydantic import across the two tool-schema systems) and lets
the real `POST /agent-tools/write_proposal` do the strict validation — consistent
with the rest of this design's "the agent's own claim is not evidence" stance. A
validation failure comes back as `{"error": ...}`, same as any other tool failure
here, so the model can revise and call it again.

Runs in its own venv (`infra/openclaw/.venv`), deliberately separate from
`backend/.venv`: the `mcp` package pulls in a newer starlette/pydantic than the
backend's pins tolerate, and this process never needs to import backend code — only
to call it over HTTP.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from mcp.server.mcpserver import MCPServer

BASE_URL = os.environ.get("AUTOETL_API_URL", "http://127.0.0.1:8000/api/agent-tools")

mcp = MCPServer("autoetl")


def _request(method: str, path: str, *, params: dict[str, Any] | None = None,
             body: dict[str, Any] | None = None) -> Any:
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        # Surfaced to the model as a tool result, not raised — same contract as
        # `write_proposal`'s validation failure: a refusal to revise, not a crash.
        try:
            detail = json.loads(exc.read())
        except Exception:
            detail = {"detail": exc.reason}
        return {"error": detail.get("detail", str(exc))}
    except urllib.error.URLError as exc:
        return {"error": f"could not reach AutoETL backend at {BASE_URL}: {exc.reason}"}


@mcp.tool()
def read_sample(file_id: int, lines: int = 50) -> str:
    """Read a file's sample head — a two-row preamble, a header on line 3, ragged
    rows, whatever a headerless file needs invented names for. Reads
    `data/samples/` only; the source file may live anywhere."""
    result = _request("GET", "/read_sample", params={"file_id": file_id, "lines": lines})
    return result.get("text", result) if isinstance(result, dict) else result


@mcp.tool()
def list_masters() -> list:
    """List every committed master schema: id, name, description. The index —
    inline this in the prompt instead of calling it once there are only a few."""
    return _request("GET", "/list_masters")


@mcp.tool()
def get_master(master_id: int) -> dict:
    """Full field list for one candidate master — name, description, dtype, regex,
    required, example_value per field. Not every master, only this one."""
    return _request("GET", f"/get_master/{master_id}")


@mcp.tool()
def test_filename_pattern(pattern: str) -> dict:
    """Run a proposed filename regex against every file ever added and report what
    it would claim. The only `identify` output with blast radius beyond its own
    draft — a greedy pattern silently claims another vendor's feed once committed."""
    return _request("POST", "/test_filename_pattern", body={"pattern": pattern})


@mcp.tool()
def check_expression(input_schema_id: int, expression: str, kind: str = "mapping") -> dict:
    """Syntax-check one expression against an input schema's columns, previewing row
    1 when a sample is available. `kind` is 'mapping' or 'precondition'."""
    return _request("POST", "/check_expression",
                    body={"input_schema_id": input_schema_id, "expression": expression, "kind": kind})


@mcp.tool()
def preview_expression(input_schema_id: int, master_field_id: int, expression: str,
                        rows: int = 20) -> dict:
    """Run an expression over up to `rows` sample rows and verdict each output
    against the target master field's regex — does this hold across the file, not
    just its first row."""
    return _request("POST", "/preview_expression", body={
        "input_schema_id": input_schema_id,
        "master_field_id": master_field_id,
        "expression": expression,
        "rows": rows,
    })


@mcp.tool()
def write_identify_proposal(
    file_id: int,
    vendor: str,
    master_schema_id: int,
    confidence: str,
    filename_patterns: list[str],
    alignment: list[dict],
    rationale: str,
    field_names: list[str] | None = None,
) -> dict:
    """Submit your finished identify proposal — the only write channel, and the last
    tool you call. `confidence` is one of high/med/low. Each `alignment` entry is
    `{"master_field": str, "source_fields": [str, ...], "confidence": "high"|"med"|"low",
    "note": str}` — one per master field you can source, `source_fields: []` for a
    field this file cannot supply. `filename_patterns` should already be verified via
    `test_filename_pattern` before you call this."""
    body = {
        "file_id": file_id,
        "vendor": vendor,
        "master_schema_id": master_schema_id,
        "confidence": confidence,
        "filename_patterns": filename_patterns,
        "field_names": field_names,
        "alignment": alignment,
        "rationale": rationale,
    }
    return _request("POST", "/write_proposal", body={"task": "identify", "body": body})


if __name__ == "__main__":
    mcp.run()  # stdio transport — what OpenClaw's subprocess spawn expects
