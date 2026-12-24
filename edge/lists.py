"""Dropdown lists the Super Admin manages. Values are always returned A to Z.

A value is {"value": "Tomcat", "parent": "Application"}; parent is used by Server sub type only.
"""
from typing import Dict, List, Optional

from .db import oid
from .domains import Domains

TYPE, SUB, ENV, OWNER = "Server type", "Server sub type", "Environment", "Owner team"
# Lists the server form always uses, and the server field that stores the value.
SERVER_FIELD = {TYPE: "server_type", SUB: "sub_type", ENV: "environment", OWNER: "owner_team"}

SEED = {
    TYPE: [("Application", ""), ("Database", ""), ("Middleware", ""), ("Web", "")],
    SUB: [("Tomcat", "Application"), ("Spring Boot", "Application"), ("JBoss", "Application"),
          ("Node.js", "Application"), ("MongoDB", "Database"), ("Oracle", "Database"), ("PostgreSQL", "Database"),
          ("MySQL", "Database"), ("Kafka", "Middleware"), ("RabbitMQ", "Middleware"), ("Redis", "Middleware"),
          ("Nginx", "Web"), ("Apache HTTP Server", "Web")],
    ENV: [("Production", ""), ("UAT", ""), ("Development", "")],
    OWNER: [("DV OPS", "")],
}


class ListError(ValueError):
    pass


def _clean(text: str, what: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        raise ListError("Enter %s." % what)
    if len(text) > 80:
        raise ListError("Use 80 characters or fewer.")
    return text


class Lists:
    def __init__(self, db):
        self.db, self.col = db, db.lists

    def seed(self) -> None:
        for name, values in SEED.items():
            self.col.update_one({"name_lower": name.lower()}, {"$setOnInsert": {
                "name": name, "system": True, "values": [{"value": v, "parent": p} for v, p in values]}}, upsert=True)

    def all(self) -> List[dict]:
        return sorted(self.col.find(), key=lambda d: d["name"].casefold())

    def get(self, list_id) -> Optional[dict]:
        return self.col.find_one({"_id": oid(list_id)})

    def named(self, name: str) -> Optional[dict]:
        return self.col.find_one({"name_lower": (name or "").lower()})

    @staticmethod
    def entries(doc: Optional[dict], parent: Optional[str] = None) -> List[dict]:
        rows = [v for v in (doc or {}).get("values", []) if parent is None or v["parent"] == parent]
        return sorted(rows, key=lambda v: (v["parent"].casefold(), v["value"].casefold()))

    def values(self, name: str, parent: Optional[str] = None) -> List[str]:
        return [v["value"] for v in self.entries(self.named(name), parent)]

    def sub_types(self) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {t: [] for t in self.values(TYPE)}
        for v in self.entries(self.named(SUB)):
            out.setdefault(v["parent"], []).append(v["value"])
        return out

    # ---- changes ----
    def create(self, name: str) -> dict:
        name = _clean(name, "a name for the list")
        if self.named(name):
            raise ListError("%s already exists." % name)
        doc = {"name": name, "name_lower": name.lower(), "system": False, "values": []}
        doc["_id"] = self.col.insert_one(doc).inserted_id
        return doc

    def _check_free(self, doc: dict, value: str, parent: str, but: str = "") -> None:
        if any(v["value"].lower() == value.lower() and v["parent"] == parent and v["value"] != but
               for v in doc["values"]):
            raise ListError("%s is already in this list." % value)

    def add(self, doc: dict, value: str, parent: str = "") -> str:
        value = _clean(value, "a value")
        if doc["name"] == SUB:
            if parent not in self.values(TYPE):
                raise ListError("Choose the server type this sub type belongs to.")
        else:
            parent = ""
        self._check_free(doc, value, parent)
        self.col.update_one({"_id": doc["_id"]}, {"$push": {"values": {"value": value, "parent": parent}}})
        return value

    def used_by(self, doc: dict, value: str, parent: str = "") -> int:
        """How many servers and domains use this value."""
        if doc["name"] in SERVER_FIELD:
            query = {SERVER_FIELD[doc["name"]]: value}
            if doc["name"] == SUB:
                query["server_type"] = parent
            domains = self.db.domains.count_documents(query) if doc["name"] == ENV else 0
            return self.db.servers.count_documents(query) + domains
        fids = self._own_fields(doc["name"])
        return self.db.servers.count_documents({"$or": [{"edits." + f: value} for f in fids]}) if fids else 0

    def _own_fields(self, list_name: str) -> List[str]:
        return [f["id"] for t in self.db.templates.find({"fields.list": list_name}) for f in t["fields"]
                if f.get("list") == list_name]

    def rename(self, doc: dict, old: str, new: str, parent: str = "") -> str:
        """Rename a value here and on every server and template that uses it."""
        new = _clean(new, "a value")
        if not any(v["value"] == old and v["parent"] == parent for v in doc["values"]):
            raise ListError("That value no longer exists.")
        self._check_free(doc, new, parent, but=old)
        self.col.update_one({"_id": doc["_id"]}, {"$set": {"values.$[v].value": new}},
                            array_filters=[{"v.value": old, "v.parent": parent}])
        field = SERVER_FIELD.get(doc["name"])
        if field:
            query = {field: old}
            if doc["name"] == SUB:
                query["server_type"] = parent
            self.db.servers.update_many(query, {"$set": {field: new}, "$inc": {"version": 1}})
            if doc["name"] == ENV:
                self._rename_in_domains(old, new)
            if field in ("server_type", "sub_type"):
                self.db.templates.update_many(query, {"$set": {field: new}})
            if doc["name"] == TYPE:
                self.col.update_one({"name_lower": SUB.lower()}, {"$set": {"values.$[v].parent": new}},
                                    array_filters=[{"v.parent": old}])
        for fid in self._own_fields(doc["name"]):
            self.db.servers.update_many({"edits." + fid: old}, {"$set": {"edits." + fid: new}, "$inc": {"version": 1}})
        return new

    def _rename_in_domains(self, old: str, new: str) -> None:
        for d in self.db.domains.find({"environment": old}):
            d["environment"] = new
            self.db.domains.update_one({"_id": d["_id"]}, {"$set": {"environment": new, "search": Domains.search_text(d)},
                                                           "$inc": {"version": 1}})

    def remove(self, doc: dict, value: str, parent: str = "") -> None:
        used = self.used_by(doc, value, parent)
        if used:
            raise ListError("%s is used %d time%s, so it can be renamed but not removed."
                            % (value, used, "" if used == 1 else "s"))
        if doc["name"] == TYPE and self.entries(self.named(SUB), value):
            raise ListError("Remove the sub types of %s first." % value)
        self.col.update_one({"_id": doc["_id"]}, {"$pull": {"values": {"value": value, "parent": parent}}})
