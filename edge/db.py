"""MongoDB connection and indexes."""
import logging
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Flask, current_app
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database

log = logging.getLogger(__name__)


def init_db(app: Flask) -> None:
    cfg = app.config["EDGE"]["mongo"]
    client = MongoClient(cfg["uri"], serverSelectionTimeoutMS=int(cfg["server_selection_timeout_ms"]), tz_aware=True)
    app.extensions["mongo_client"] = client
    app.extensions["mongo_db"] = client[cfg["db_name"]]
    ensure_indexes(app.extensions["mongo_db"])


def get_db() -> Database:
    return current_app.extensions["mongo_db"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def oid(value):
    """ObjectId from text, or None when it isn't one."""
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        return None


def ensure_indexes(db: Database) -> None:
    db.users.create_index([("username_lower", ASCENDING)], unique=True, name="uniq_username")
    db.login_failures.create_index([("at", ASCENDING)], expireAfterSeconds=900, name="ttl")
    db.login_failures.create_index([("key", ASCENDING)], name="key")
    db.lists.create_index([("name_lower", ASCENDING)], unique=True, name="uniq_list")
    db.templates.create_index([("name_lower", ASCENDING)], unique=True, name="uniq_template")
    db.servers.create_index([("ip", ASCENDING)], unique=True, name="uniq_ip")
    db.servers.create_index([("host_lower", ASCENDING)], name="host")
    db.servers.create_index([("server_type", ASCENDING), ("environment", ASCENDING)], name="type_env")
    db.readings.create_index([("at", ASCENDING)], expireAfterSeconds=7200, name="ttl")
    db.notes.create_index([("server_id", ASCENDING), ("at", DESCENDING)], name="server_notes")
    db.servers.create_index([("short_lower", ASCENDING)], name="short_name")
    # Servers that already shared a name when this rule came have no name_key, except the oldest of them.
    db.servers.create_index([("name_key", ASCENDING)], unique=True, name="uniq_name",
                            partialFilterExpression={"name_key": {"$type": "string"}})
    db.documents.create_index([("server_id", ASCENDING), ("name_lower", ASCENDING)], unique=True, name="uniq_name")
    db.documents.create_index([("at", DESCENDING)], name="at")
    db.domains.create_index([("name", ASCENDING)], unique=True, name="uniq_domain")
    db.domains.create_index([("next_check", ASCENDING)], name="next_check")
    db.audit.create_index([("at", DESCENDING)], name="at")


def ping() -> bool:
    try:
        current_app.extensions["mongo_client"].admin.command("ping")
        return True
    except Exception as exc:
        log.error("MongoDB ping failed: %s", exc)
        return False
