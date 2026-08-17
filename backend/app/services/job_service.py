"""Job service — the status state machine, scheduler, and rerun lineage (§3.11).
Reruns always create a child job with a fresh output_dir; nothing is overwritten."""
