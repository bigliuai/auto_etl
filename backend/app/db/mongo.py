"""MongoDB connection for the agent proposal store.

Proposals are variable-shape documents (identify, map, repair) that the agent bridge
writes after validation. A single `proposals` collection with a compound unique index
on (task, key) enforces the overwrite-on-same-target semantic the filesystem approach
used via stable filenames.

Connection is lazy: the first call to get_client() creates the singleton. The app
lifespan calls ensure_indexes() at startup and close() at shutdown.
"""

from __future__ import annotations

from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from ..core import config

_client: MongoClient | None = None


def get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(config.MONGO_URI)
    return _client


def get_db() -> Database:
    return get_client()[config.MONGO_DB]


def proposals_collection() -> Collection:
    return get_db()["proposals"]


def ensure_indexes() -> None:
    coll = proposals_collection()
    coll.create_index([("task", 1), ("key", 1)], unique=True)


def close() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None
