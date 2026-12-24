"""Which columns the server list shows. One choice for everyone, made by a Super Admin.

The server's own details are kept in db.settings. The rest is the "table" tick on the fields of each template.
"""
from typing import Dict, List

from .db import utcnow

# heading: [(key, label, shown until someone chooses)]
CORE = {
    "Address": [("ip", "IP address", True), ("nat_ip", "NAT IP", True)],
    "Type": [("server_type", "Server type", True), ("sub_type", "Server sub type", True),
             ("environment", "Environment", True), ("owner_team", "Owner team", False)],
}


def core_shown(db) -> Dict[str, bool]:
    saved = (db.settings.find_one({"_id": "server_list"}) or {}).get("core", {})
    return {key: bool(saved.get(key, first)) for items in CORE.values() for key, _, first in items}


def sections(template: dict) -> List[dict]:
    """[{"name", "ticks": [{"name", "label", "on"}]}] of the fields a template keeps."""
    identity = set(filter(None, (template.get("identity") or {}).values()))
    out: Dict[str, List[dict]] = {}
    for f in template["fields"]:
        if not f["keep"] or f["id"] in identity:
            continue
        if f["kind"] == "value":
            out.setdefault(f["group"], []).append({"name": _name(template, f), "label": _label(f), "on": f["table"]})
        else:
            out.setdefault(f["label"], []).extend(
                {"name": _name(template, f, c), "label": _label(c), "on": f["table"] and c["table"]}
                for c in f["columns"] if c["keep"])
    return [{"name": name, "ticks": ticks} for name, ticks in out.items()]


def _label(item: dict) -> str:
    return "%s (%s)" % (item["label"], item["unit"]) if item["unit"] else item["label"]


def _name(template: dict, field: dict, column: dict = None) -> str:
    return ".".join(["t", str(template["_id"]), field["id"]] + ([column["id"]] if column else []))


def save(db, templates: List[dict], form, user: str) -> None:
    db.settings.update_one({"_id": "server_list"}, {"$set": {
        "core": {key: bool(form.get("core." + key)) for items in CORE.values() for key, _, _ in items},
        "updated_by": user, "updated_at": utcnow()}}, upsert=True)
    for t in templates:
        if not form.get("template.%s" % t["_id"]):
            continue  # added by someone else after this page was opened
        fields = []
        for f in t["fields"]:
            f = dict(f)
            if f["keep"] and f["kind"] == "value":
                f["table"] = bool(form.get(_name(t, f)))
            elif f["keep"]:
                f["columns"] = [dict(c, table=bool(c["keep"] and form.get(_name(t, f, c)))) for c in f["columns"]]
                f["table"] = any(c["table"] for c in f["columns"])
            fields.append(f)
        db.templates.update_one({"_id": t["_id"]}, {"$set": {"fields": fields, "updated_by": user, "updated_at": utcnow()}})
