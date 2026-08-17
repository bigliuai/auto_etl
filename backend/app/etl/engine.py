"""The per-job state machine (§4):

  IMPORT -> PRECONDITION -> MAP -> VALIDATE -> EXPORT -> FINISHED
  any step error -> AgentOrchestrator.handle(issue) -> retry step | INTERRUPTED

Reads its effective config as committed-schema values overlaid with the job overrides
for this run. Resume re-enters at jobs.current_step, not from scratch."""
