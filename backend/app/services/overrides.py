"""Applies a validated proposal as a job_overrides row and logs the ai_interventions
row + ai_fix job event. A fix applies to the RUN, never to the committed schema (§3.13)."""
