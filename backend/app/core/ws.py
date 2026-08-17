"""WebSocket hub. One connection per client; broadcasts `feed_event` and job-event
messages. job_events rows are pushed as they are written, so the live timeline and
the reload timeline are the same code path (§3.12).
"""
