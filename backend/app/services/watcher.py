"""watchdog on data/inbox. Size-stable >=3s, then fingerprint the first KB, then the
two-factor match: filename_pattern AND structure_fingerprint must both agree.
Exactly one match => create a job; zero or ambiguous => triage/draft agent (§4)."""
