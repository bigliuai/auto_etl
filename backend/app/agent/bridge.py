"""The single seam to the agentic half (§4):

    agent_bridge.run(task, context) -> proposal_json

Dispatches to an OpenClaw sub-agent, waits for the proposal file to land in
data/proposals/, validates it against a strict JSON schema, returns it.


THE DEV-MACHINE BOUNDARY
------------------------
The full agentic half runs on macOS too — OpenClaw natively, OpenShell and NemoClaw
via Docker Desktop. Only *local* Nemotron inference is GB10-only (no CUDA on Apple
Silicon), so the laptop routes inference to NVIDIA Cloud NIM instead. See
infra/README.md for the known macOS gaps.

Selected by AUTOETL_AGENT_MODE:

    stub    replay canned proposals from fixtures/proposals/ keyed by task +
            issue_key. No model, no network, no Docker — instant and deterministic,
            which is what makes the fix-it loop unit-testable. Use in tests and in
            the tight edit loop.
    direct  call an OpenAI-compatible endpoint with the same prompt templates,
            skipping OpenClaw entirely. Two uses: a small local model (Ollama) on the
            laptop for real generation without the sandbox, and the documented
            fallback if NemoClaw's early preview state bites on the day.
    bridge  the real OpenClaw sub-agents inside OpenShell. Works on BOTH machines;
            only the inference route behind it differs.

All three return the same validated proposal JSON, so nothing downstream — the
orchestrator, ai_interventions, job_overrides, the diff cards — can tell them apart.

Run `bridge` locally too, not just `stub`. Sandbox policy violations, tool
permission errors, and proposal-schema mismatches are exactly the failures you do
not want to meet for the first time on hackathon morning.
"""
