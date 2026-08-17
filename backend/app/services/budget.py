"""Retry-budget manager (§4, §3.13). Budget is scoped to an issue_key
(step, field?, error_class): new key => fresh budget, only consecutive failed fixes
on the same key decrement it, zero => INTERRUPTED. The in-memory dict is a cache over
the ai_interventions ledger, so a restart mid-run does not hand out a fresh budget."""
