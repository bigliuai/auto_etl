"""Optional MongoDB Community Edition mirror for immutable audit documents.

SQLite remains the transactional source of truth. MongoDB is additive: it gives the
agent evidence, proposals, and repair history a document-native home without putting
the working job state machine behind a last-minute database migration.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any

from ..core import config

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _collection():
    from pymongo import MongoClient

    client = MongoClient(
        config.MONGODB_URI,
        appname="autoetl-local-agent",
        connectTimeoutMS=500,
        serverSelectionTimeoutMS=500,
    )
    return client[config.MONGODB_DATABASE]["audit_events"]


def status() -> dict[str, Any]:
    """Return a small health payload without making MongoDB mandatory for core ETL."""
    if not config.MONGODB_ENABLED:
        return {"enabled": False, "status": "disabled"}
    try:
        collection = _collection()
        collection.database.client.admin.command("ping")
        return {
            "enabled": True,
            "status": "ok",
            "database": collection.database.name,
            "collection": collection.name,
            "documents": collection.estimated_document_count(),
        }
    except Exception as exc:  # PyMongo exposes several topology/timeout subclasses.
        return {"enabled": True, "status": "unavailable", "error": str(exc)}


def mirror_event(row: dict[str, Any]) -> bool:
    """Idempotently mirror one committed-shape SQLite event as a BSON document."""
    if not config.MONGODB_ENABLED:
        return False

    document = dict(row)
    detail = document.pop("detail_json", None)
    if detail:
        try:
            document["detail"] = json.loads(detail)
        except json.JSONDecodeError:
            document["detail_raw"] = detail
    document["sqlite_event_id"] = int(document.pop("id"))
    document["storage_role"] = "agent_audit_mirror"

    try:
        _collection().update_one(
            {"sqlite_event_id": document["sqlite_event_id"]},
            {"$set": document},
            upsert=True,
        )
        return True
    except Exception as exc:
        # A sponsor integration must never turn a working ETL run into a failed one.
        log.warning("MongoDB audit mirror unavailable: %s", exc)
        return False
