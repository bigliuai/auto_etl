"""Audit middleware — every mutating request and every agent tool call writes one
`events` row (§3.4). Feed and audit trail are the same table; request_id groups the
rows emitted by a single request.
"""
