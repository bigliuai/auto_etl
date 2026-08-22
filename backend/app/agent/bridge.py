"""The single seam to the agentic half (agent-design_v1 §2.2, §11):

    bridge.run(task, context) -> proposal dict, validated against models.proposals

Three modes, selected by `AUTOETL_AGENT_MODE`:

    stub    replay a canned proposal from fixtures/proposals/<task>.<key>.json.
            No model, no network. Default — safe to import with nothing running.
    direct  a bare OpenAI-compatible endpoint (Ollama, NVIDIA NIM), no OpenClaw.
            NOT YET IMPLEMENTED — raises BridgeError. It needs its own client-side
            tool loop (Toolbox + while-loop, à la the OpenClaw notebook's §2-6),
            since there is no Gateway underneath it to resolve `autoetl__*` calls.
    bridge  a real OpenClaw agent (openclaw/identify, openclaw/map, openclaw/repair)
            over the Gateway's OpenAI-compatible endpoint. This is the mode that's
            actually built and tested.

All three return the same validated proposal dict, so nothing downstream — the
future orchestrator, `ai_interventions`, `job_overrides`, the diff cards — can tell
them apart.

WHY `bridge` MODE DOESN'T INJECT write_proposal AS A CLIENT TOOL
-----------------------------------------------------------------
An earlier version of this design had the proposal schema added per-call as a
client-side tool (the OpenClaw notebook's `emit` trick, forcing structured output
around the fact that the Gateway silently ignores `response_format`). Tried for
real: addressing a persona agent that already carries the `autoetl` MCP toolset,
plus one more tool the Gateway can't itself resolve, reliably hung the request with
no response at all — mixing server-resolved and client-resolved tools in the same
call isn't a supported shape here.

The fix that's actually deployed: each task's proposal shape is fixed (it varies by
*task*, not by call), so `write_identify_proposal`, `write_map_proposal` and
`write_repair_proposal` are ordinary static MCP tools in `agent_tools_mcp.py`,
resolved by the Gateway exactly like `read_sample` or `list_masters`. `bridge.run`
in `bridge` mode therefore does the plainest thing possible: send one user message
to the task's OpenClaw agent, let the Gateway's own tool loop run to completion, and
then read the proposal *off disk* — the model's prose response is not the answer,
the file `write_identify_proposal` caused the backend to write is.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..core import config
from ..models.proposals import PROPOSAL_SCHEMAS

FIXTURES_DIR = config.REPO_ROOT / "fixtures" / "proposals"

#: openclaw agent id per task. All three are registered.
TASK_AGENTS = {
    "identify": "openclaw/identify",
    "map": "openclaw/map",
    "repair": "openclaw/repair",
}

#: How long a real agent call is allowed to run. Local inference plus a handful of
#: tool round-trips has taken 1-2 minutes in testing; this is a generous ceiling; not
#: a target.
BRIDGE_TIMEOUT_S = 280

_OPENCLAW_CONFIG_PATH = Path.home() / ".openclaw" / "openclaw.json"


class BridgeError(Exception):
    """Anything that keeps a task from returning a validated proposal: an
    unreachable Gateway, a missing fixture, a mode that isn't wired up yet, or an
    agent that finished without ever calling its write tool."""


def _mode() -> str:
    return os.environ.get("AUTOETL_AGENT_MODE", "stub")


def _proposal_key(task: str, context: dict[str, Any]) -> str:
    """Must match `agent_tools_service._proposal_key`'s naming — that function names
    the file a proposal actually lands under; this one has to predict it before
    reading it back. Duplicated rather than imported: three lines, and importing
    across the agent/services boundary for this alone isn't worth the coupling."""
    if task == "identify":
        return f"file-{context['file_id']}"
    if task == "map":
        return f"schema-{context['input_schema_id']}-field-{context['master_field_id']}"
    if task == "repair":
        return context["issue_key"].replace(":", "_")
    raise BridgeError(f"unknown task {task!r}")


def _proposal_path(task: str, context: dict[str, Any]) -> Path:
    return config.PROPOSALS_DIR / task / f"{_proposal_key(task, context)}.json"


def run(task: str, context: dict[str, Any]) -> dict[str, Any]:
    """Cross the bridge for one task and return its validated proposal.

    `context` carries what the task needs to build its message and to know which
    proposal file to expect back — for `identify`, just `{"file_id": ...}`; see
    §4.2 for why that's enough (the agent pulls masters/fields/samples itself via
    its tools rather than needing them pre-assembled and injected here).
    """
    mode = _mode()
    if mode == "stub":
        proposal = _run_stub(task, context)
    elif mode == "direct":
        proposal = _run_direct(task, context)
    elif mode == "bridge":
        proposal = _run_bridge(task, context)
    else:
        raise BridgeError(f"unknown AUTOETL_AGENT_MODE {mode!r}")

    schema_cls = PROPOSAL_SCHEMAS.get(task)
    if schema_cls is None:
        raise BridgeError(f"unknown task {task!r}")
    return schema_cls.model_validate(proposal).model_dump(mode="json")


def _run_stub(task: str, context: dict[str, Any]) -> dict[str, Any]:
    path = FIXTURES_DIR / f"{task}.{_proposal_key(task, context)}.json"
    if not path.exists():
        raise BridgeError(
            f"no stub fixture at {path} — capture one from a real `bridge` run, "
            f"or add it by hand for the case you're testing"
        )
    return json.loads(path.read_text())


def _run_direct(task: str, context: dict[str, Any]) -> dict[str, Any]:
    raise BridgeError(
        "AUTOETL_AGENT_MODE=direct is not implemented yet — it needs its own "
        "client-side tool loop (no Gateway underneath it to resolve autoetl__* "
        "calls). Use 'bridge' (real OpenClaw) or 'stub' (fixtures) for now."
    )


def _gateway() -> tuple[str, str]:
    try:
        cfg = json.loads(_OPENCLAW_CONFIG_PATH.read_text())
    except OSError as exc:
        raise BridgeError(f"could not read OpenClaw config at {_OPENCLAW_CONFIG_PATH}: {exc}") from exc
    token = cfg["gateway"]["auth"]["token"]
    port = cfg["gateway"].get("port", 18789)
    return f"http://127.0.0.1:{port}/v1", token


def _render_message(task: str, context: dict[str, Any]) -> str:
    if task == "identify":
        return (
            f"A file has arrived: file_id={context['file_id']}. Work through it "
            f"using your tools, then call write_identify_proposal to submit your "
            f"finding."
        )
    if task == "map":
        return (
            f"Write the expression for input_schema_id={context['input_schema_id']}, "
            f"master_field_id={context['master_field_id']}. Work through it using "
            f"your tools, then call write_map_proposal to submit it."
        )
    if task == "repair":
        return (
            f"Job {context['job_id']} failed with issue_key={context['issue_key']!r}. "
            f"Work through it using your tools, then call write_repair_proposal to "
            f"submit your fix."
        )
    raise BridgeError(f"'bridge' mode has no message template for task {task!r} yet")


def _run_bridge(task: str, context: dict[str, Any]) -> dict[str, Any]:
    agent = TASK_AGENTS.get(task)
    if agent is None:
        raise BridgeError(f"no OpenClaw agent registered for task {task!r} yet")

    base_url, token = _gateway()
    body = {"model": agent, "messages": [{"role": "user", "content": _render_message(task, context)}]}
    req = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=BRIDGE_TIMEOUT_S) as resp:
            json.loads(resp.read())  # discard the prose; the write tool is the answer
    except urllib.error.URLError as exc:
        raise BridgeError(f"could not reach OpenClaw Gateway at {base_url}: {exc}") from exc

    path = _proposal_path(task, context)
    if not path.exists():
        raise BridgeError(
            f"{agent} finished without writing a proposal to {path} — it may have "
            f"run out of turns, or answered in prose instead of calling its write tool"
        )
    return json.loads(path.read_text())
