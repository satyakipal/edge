"""Server templates: which fields to keep from a reading, and which show in the server list."""
import json
import secrets
from pathlib import Path
from typing import List, Optional

from pymongo.errors import DuplicateKeyError

from . import shape
from .db import oid, utcnow
from .lists import ListError, _clean
from .upgrade import FORMAT

SAMPLE = Path(__file__).with_name("sample_reading.json")


class TemplateError(ValueError):
    pass


class Templates:
    def __init__(self, db):
        self.db, self.col = db, db.templates

    def seed(self) -> None:
        """A ready template for the Edge host script, only when there are none at all."""
        if self.col.estimated_document_count() == 0:
            fields = shape.discover(json.loads(SAMPLE.read_text(encoding="utf-8")))
            self.col.update_one({"name_lower": "standard linux server"}, {"$setOnInsert": self._doc(
                "Standard Linux server", "", "", "", fields, shape.guess_identity(fields), "system")}, upsert=True)

    @staticmethod
    def _doc(name, server_type, sub_type, sample_url, fields, identity, user) -> dict:
        now = utcnow()
        return {"name": name, "name_lower": name.lower(), "server_type": server_type, "sub_type": sub_type,
                "format": FORMAT, "sample_url": sample_url, "fields": fields, "identity": identity, "created_by": user,
                "created_at": now, "updated_by": user, "updated_at": now}

    def all(self) -> List[dict]:
        return sorted(self.col.find(), key=lambda t: t["name"].casefold())

    def get(self, template_id) -> Optional[dict]:
        return self.col.find_one({"_id": oid(template_id)})

    def used_by(self, template: dict) -> int:
        return self.db.servers.count_documents({"template_id": template["_id"]})

    def create(self, name: str, url: str, data: dict, user: str) -> dict:
        name = self._name(name)
        fields = shape.discover(data)
        doc = self._doc(name, "", "", url, fields, shape.guess_identity(fields), user)
        try:
            doc["_id"] = self.col.insert_one(doc).inserted_id
        except DuplicateKeyError:
            raise TemplateError("A template called %s already exists." % name)
        return doc

    @staticmethod
    def _name(name: str) -> str:
        try:
            return _clean(name, "a name for the template")
        except ListError as exc:
            raise TemplateError(str(exc))

    def refresh(self, template: dict, url: str, data: dict, user: str) -> int:
        """Add fields that a new reading has and this template doesn't. Returns how many."""
        fields = shape.merge(template["fields"], shape.discover(data))
        self.col.update_one({"_id": template["_id"]}, {"$set": {
            "fields": fields, "sample_url": url, "updated_by": user, "updated_at": utcnow()}})
        return len(fields) - len(template["fields"])

    def update(self, template: dict, form, user: str) -> None:
        name = self._name(form.get("name"))
        fields = []
        for f in template["fields"]:
            fid = f["id"]
            if form.get("drop." + fid) and f["source"] == "own":
                continue
            f = dict(f, keep=bool(form.get("keep." + fid)), table=bool(form.get("table." + fid)),
                     label=self._short(form.get("label." + fid), f["label"]),
                     tab=self._short(form.get("tab." + fid), f["tab"]))
            if f["kind"] == "list":
                f["columns"] = [dict(c, keep=bool(form.get("ck.%s.%s" % (fid, c["id"]))),
                                     table=bool(form.get("ct.%s.%s" % (fid, c["id"]))),
                                     label=self._short(form.get("cl.%s.%s" % (fid, c["id"])), c["label"]))
                                for c in f["columns"]]
                if f["keep"] and f["columns"] and not any(c["keep"] for c in f["columns"]):
                    raise TemplateError("%s is kept, so keep at least one of its columns too." % f["label"])
            fields.append(f)
        ids = {f["id"] for f in fields if f["kind"] == "value" and f["source"] == "host"}
        identity = {k: form.get("identity." + k, "") for k in ("host", "ip", "nat_ip")}
        identity = {k: v if v in ids else "" for k, v in identity.items()}
        chosen = [v for v in identity.values() if v]
        if len(chosen) != len(set(chosen)):
            raise TemplateError("Host name, IP address and NAT IP must come from different fields.")
        own = " ".join((form.get("own_label") or "").split())[:80]
        if own:
            tab = self._short(form.get("own_tab"), shape.GENERAL)
            fields.append({"id": "o" + secrets.token_hex(6), "source": "own", "path": [], "kind": "value", "label": own,
                           "unit": "", "tab": tab, "group": "More details" if tab == shape.GENERAL else tab,
                           "keep": True, "table": False, "list": form.get("own_list") or ""})
        try:
            self.col.update_one({"_id": template["_id"]}, {"$set": {
                "name": name, "name_lower": name.lower(), "server_type": form.get("server_type", ""),
                "sub_type": form.get("sub_type", ""), "fields": fields, "identity": identity,
                "updated_by": user, "updated_at": utcnow()}})
        except DuplicateKeyError:
            raise TemplateError("A template called %s already exists." % name)

    @staticmethod
    def _short(text, fallback: str) -> str:
        return " ".join((text or "").split())[:80] or fallback

    def remove(self, template: dict) -> None:
        used = self.used_by(template)
        if used:
            raise TemplateError("%d server%s this template, so it can't be removed."
                                % (used, " uses" if used == 1 else "s use"))
        self.col.delete_one({"_id": template["_id"]})
