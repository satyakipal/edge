"""Servers: creating them from a reading or by hand, editing, and reading a host again."""
import ipaddress
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from pymongo.errors import DuplicateKeyError

from . import names, shape, upgrade
from .documents import Documents
from .db import oid, utcnow

MAX_TEXT = 500
MANUAL_ROWS = 200
STATUS = ("Active", "Terminated")


class ServerError(ValueError):
    """`server` is the saved server that is in the way, if there is one."""

    def __init__(self, message: str, server: Optional[dict] = None):
        super().__init__(message)
        self.server = server


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    return " ".join(str(value or "").split())[:limit]


def _join(words: List[str]) -> str:
    return " ".join(" ".join(words).lower().split())[:60000]


def _typed(text: str, like: Any) -> Any:
    """Keep numbers as numbers when the host sent a number."""
    if isinstance(like, (int, float)) and not isinstance(like, bool):
        num = shape.number(text)
        if num is not None:
            return int(num) if num.is_integer() else num
    return text


def identity(template: dict, data: dict, url: str) -> Dict[str, str]:
    """Host name, IP and NAT IP from a reading. Missing ones are ''."""
    paths = {f["id"]: f["path"] for f in template["fields"] if f["source"] == "host"}
    out = {}
    for key in ("host", "ip", "nat_ip"):
        path = paths.get((template.get("identity") or {}).get(key))
        value = shape.pick(data, path) if path else None
        out[key] = _text(value, 200) if isinstance(value, (str, int)) else ""
    if not out["ip"]:
        try:
            out["ip"] = str(ipaddress.ip_address(urlsplit(url).hostname or ""))
        except ValueError:
            pass
    return out


class Servers:
    def __init__(self, db):
        self.db, self.col = db, db.servers

    def get(self, server_id) -> Optional[dict]:
        return self.col.find_one({"_id": oid(server_id)})

    # ---- list ----
    @staticmethod
    def _query(q: str, server_type: str, environment: str, status: str) -> dict:
        query: Dict[str, Any] = {}
        if q.strip():
            query["search"] = {"$regex": re.escape(" ".join(q.lower().split()))}
        if server_type:
            query["server_type"] = server_type
        if environment:
            query["environment"] = environment
        if status in STATUS:
            query["terminated"] = {"$ne": None} if status == "Terminated" else None
        return query

    def matching(self, q: str = "", server_type: str = "", environment: str = "", status: str = "") -> List[dict]:
        """Every server the filters let through, for the Excel file."""
        return list(self.col.find(self._query(q, server_type, environment, status)).sort([("host_lower", 1), ("ip", 1)]))

    def find(self, q: str = "", server_type: str = "", environment: str = "", status: str = "", page: int = 1,
             size: int = 25) -> dict:
        query = self._query(q, server_type, environment, status)
        total = self.col.count_documents(query)
        pages = max(1, -(-total // size))
        page = min(max(1, page), pages)
        rows = list(self.col.find(query).sort([("host_lower", 1), ("ip", 1)]).skip((page - 1) * size).limit(size))
        return {"rows": rows, "total": total, "page": page, "pages": pages, "size": size,
                "first": (page - 1) * size + 1 if total else 0, "last": min(total, page * size)}

    # ---- a new server ----
    def check_free(self, host: str, ip: str, server_id=None) -> None:
        """Refuse a name or an IP address that another server has. Terminated servers keep theirs."""
        others = {"_id": {"$ne": server_id}}
        other = self.col.find_one(dict(others, ip=ip)) if ip else None
        if other:
            raise ServerError("%s is already in Edge, as the %sserver %s." % (
                ip, "terminated " if other.get("terminated") else "", names.short(other["host"])), other)
        other = self.col.find_one(dict(others, short_lower=names.short(host).lower())) if host else None
        if other:
            raise ServerError("The name %s is already in Edge, for the %sserver with IP address %s. Every server needs its own name." % (
                names.short(host), "terminated " if other.get("terminated") else "", other["ip"]), other)

    @staticmethod
    def draft(template: dict, base: dict, data: Optional[dict] = None, url: str = "") -> dict:
        """An unsaved server, for the check-details screen."""
        doc = {"template_id": template["_id"], "template_name": template["name"], "url": url, "version": 1,
               "source": "url" if data is not None else "manual", "reading": json.dumps(data or {}), "seen": "{}",
               "format": upgrade.FORMAT, "edits": {}, "row_edits": {}, "manual_rows": {}, "nat_edited": False,
               "host": "", "ip": "", "nat_ip": "", "server_type": "", "sub_type": "", "environment": "",
               "owner_team": ""}
        doc.update(base)
        if data is not None:
            doc.update(identity(template, data, url))
            if data.get("from_old_script"):
                doc["old_services"] = {"chosen": [], "names": [r["name"] for r in data["services"]]}
        # None = not chosen yet, so every row starts ticked.
        doc["keep"] = {}
        return doc

    def create(self, doc: dict, template: dict, form, user: str, choices: dict) -> dict:
        locked = {k: doc[k] for k in ("host", "ip")} if doc["source"] == "url" else {"host": "", "ip": ""}
        self.apply(doc, template, form, True, choices)
        doc["host"] = locked["host"] or _text(form.get("host"), 200)
        doc["ip"] = locked["ip"] or _text(form.get("ip"), 60)
        if not doc["host"] or not doc["ip"]:
            raise ServerError("Enter a host name and an IP address.")
        try:
            doc["ip"] = str(ipaddress.ip_address(doc["ip"]))
        except ValueError:
            raise ServerError("%s is not a valid IP address." % doc["ip"])
        now = utcnow()
        doc.update(created_at=now, created_by=user, updated_at=now, updated_by=user,
                   last_read_at=now if doc["source"] == "url" else None, last_error="")
        self._finish(doc, template)
        doc["name_key"] = doc["short_lower"]
        self.check_free(doc["host"], doc["ip"])
        try:
            doc["_id"] = self.col.insert_one(doc).inserted_id
        except DuplicateKeyError:  # someone else saved it a moment ago
            self.check_free(doc["host"], doc["ip"])
            raise ServerError("Another server has this name or IP address. Try again.")
        return doc

    @staticmethod
    def _finish(doc: dict, template: dict) -> None:
        """Search text, and the last known rows of everything kept."""
        tabs = shape.display(doc, template)
        words = [doc["host"], doc["ip"], doc["nat_ip"], doc["server_type"], doc["sub_type"], doc["environment"],
                 doc["owner_team"]]
        for tab in tabs:
            for _, items in tab["groups"]:
                words += [i["raw"] for i in items]
            for lst in tab["lists"]:
                words += [" ".join(c["raw"] for c in r["cells"]) for r in lst["kept"]]
        doc["search"] = _join(words)
        every = shape.all_services(doc, template)
        doc["search_all"] = _join(words + [" ".join(c["raw"] for c in r["cells"]) for r in (every["rows"] if every else [])
                                           if not r["keep"]])
        doc["host_lower"], doc["short_lower"] = doc["host"].lower(), names.short(doc["host"]).lower()
        if doc["source"] != "url":
            return
        data, old, seen = json.loads(doc["reading"]), json.loads(doc.get("seen") or "{}"), {}
        for f in template["fields"]:
            if f["kind"] == "list" and f["id"] in doc["keep"]:
                now = {r["key"]: r["cells"] for r in shape.rows_of(f, data, doc["keep"][f["id"]])}
                seen[f["id"]] = {k: now.get(k) or (old.get(f["id"]) or {}).get(k, {}) for k in doc["keep"][f["id"]]}
        doc["seen"] = json.dumps(seen)

    # ---- the form ----
    @staticmethod
    def apply(doc: dict, template: dict, form, is_admin: bool, choices: dict) -> List[str]:
        """Copy the submitted form into `doc`. Returns the labels that changed.

        Editors change values that are already there. Only a Super Admin chooses which rows are kept.
        """
        changed: List[str] = []
        for key, label in (("server_type", "Server type"), ("sub_type", "Server sub type"),
                           ("environment", "Environment"), ("owner_team", "Owner team")):
            if key not in form:
                continue
            value = _text(form.get(key), 80)
            allowed = choices[key](_text(form.get("server_type", doc["server_type"]), 80)) if key == "sub_type" else choices[key]()
            if value != doc[key] or (key == "sub_type" and "Server type" in changed):
                if value and value not in allowed:
                    raise ServerError("Choose %s from its list." % label.lower())
                if value != doc[key]:
                    changed.append(label)
                doc[key] = value
        if "nat_ip" in form and _text(form.get("nat_ip"), 60) != doc["nat_ip"]:
            doc["nat_ip"], doc["nat_edited"] = _text(form.get("nat_ip"), 60), True
            changed.append("NAT IP")

        manual = doc["source"] == "manual"
        for tab in shape.display(doc, template):
            for _, items in tab["groups"]:
                for it in items:
                    f, name = it["field"], "f." + it["field"]["id"]
                    if name not in form or _text(form.get(name)) == it["raw"]:
                        continue
                    value = _text(form.get(name))
                    if f.get("list") and value and value not in choices["list"](f["list"]):
                        raise ServerError("Choose %s from its list." % f["label"])
                    said = None if manual or f["source"] == "own" else shape.plain(
                        shape.pick(json.loads(doc["reading"]), f["path"]))
                    if value == shape.raw_text(said):
                        doc["edits"].pop(f["id"], None)
                    else:
                        doc["edits"][f["id"]] = _typed(value, said)
                    changed.append(f["label"])
            for lst in tab["lists"]:
                fid, label = lst["field"]["id"], lst["field"]["label"]
                if manual:
                    if Servers._manual_rows(doc, lst, form, is_admin):
                        changed.append(label)
                    continue
                if is_admin and form.get("kp." + fid):
                    ticked = set(form.getlist("k." + fid))
                    keep = [r["key"] for r in lst["rows"] if r["key"] in ticked]
                    if sorted(keep) != sorted(r["key"] for r in lst["kept"]):
                        changed.append(label)
                    Servers._choose(doc, lst["field"], keep, [r["key"] for r in lst["rows"]])
                if Servers._row_edits(doc, lst, form, is_admin):
                    changed.append(label)
        return list(dict.fromkeys(changed))

    @staticmethod
    def _choose(doc: dict, field: dict, keep: List[str], shown: List[str]) -> None:
        """Keep these rows. Services that were left out are remembered, so that a new reading does not add them."""
        doc["keep"][field["id"]] = keep
        if shape.is_services(field):
            out = [k for k in dict.fromkeys(list(doc.get("declined") or []) + shown) if k not in keep]
            doc["declined"] = out[-shape.MAX_ROWS:]

    def choose_services(self, doc: dict, template: dict, form, user: str) -> bool:
        """The ticks of the All services tab. False when nothing changed."""
        every = shape.all_services(doc, template)
        try:
            version = int(form.get("version", ""))
        except ValueError:
            raise ServerError("Open the server again, then make your changes.")
        if every is None:
            raise ServerError("This server has no services list.")
        ticked, shown = set(form.getlist("s")), [r["key"] for r in every["rows"]]
        keep = [k for k in shown if k in ticked]
        if keep == [r["key"] for r in every["rows"] if r["keep"]]:
            return False
        self._choose(doc, every["field"], keep, shown)
        self._save(doc, template, user, version)
        return True

    @staticmethod
    def _new_services(doc: dict, field: dict, data: dict) -> None:
        """Java, Python, Node.js, Nginx and Geth services that start running later are kept by default."""
        keep = doc["keep"][field["id"]]
        before = [r["key"] for r in shape.list_rows(field, json.loads(doc["reading"]))]
        first = bool(doc.get("old_services")) and not data.get("from_old_script")
        upgrade.new_rows(doc, field, data)
        now = [r["key"] for r in shape.list_rows(field, data)]
        if not first:
            out = set(doc.get("declined") or []) | (set(before) - set(keep))
            keep += [k for k in now if k not in keep and k not in out]
        Servers._choose(doc, field, keep, before + now)

    @staticmethod
    def _row_edits(doc: dict, lst: dict, form, is_admin: bool) -> bool:
        fid, touched = lst["field"]["id"], False
        edits = doc["row_edits"].setdefault(fid, {})
        data = {r["key"]: r["cells"] for r in shape.rows_of(lst["field"], json.loads(doc["reading"]),
                                                            doc["keep"].get(fid))}
        for r in lst["rows"] if is_admin else lst["kept"]:
            for c in r["cells"]:
                cid = c["column"]["id"]
                name = "r.%s.%s.%s" % (fid, r["key"], cid)
                if name not in form or _text(form.get(name)) == c["raw"]:
                    continue
                value, said = _text(form.get(name)), data.get(r["key"], {}).get(cid)
                mine = edits.setdefault(r["key"], {})
                if value == shape.raw_text(said):
                    mine.pop(cid, None)
                else:
                    mine[cid] = _typed(value, said)
                touched = True
        doc["row_edits"][fid] = {k: v for k, v in edits.items() if v}
        if not doc["row_edits"][fid]:
            del doc["row_edits"][fid]
        return touched

    @staticmethod
    def _manual_rows(doc: dict, lst: dict, form, is_admin: bool) -> bool:
        fid = lst["field"]["id"]
        if not form.get("kp." + fid):
            return False
        old = [{c["column"]["id"]: c["raw"] for c in r["cells"]} for r in lst["rows"]]
        # The form lists its rows, because a Super Admin can add and remove some.
        indexes = [i for i in form.getlist("mr." + fid) if i.isdigit()][:MANUAL_ROWS]
        if not is_admin:
            indexes = [str(i) for i in range(len(old))]
        rows = []
        for i in indexes:
            row = {c["id"]: _text(form.get("r.%s.%s.%s" % (fid, i, c["id"]))) for c in lst["columns"]}
            if any(row.values()):
                rows.append(row)
        doc["manual_rows"][fid] = rows
        return rows != [r for r in old if any(r.values())]

    # ---- changes to a saved server ----
    def _save(self, doc: dict, template: dict, user: str, version: int) -> None:
        doc.update(updated_at=utcnow(), updated_by=user, version=version + 1)
        self._finish(doc, template)
        body = {k: v for k, v in doc.items() if k != "_id"}
        try:
            saved = self.col.update_one({"_id": doc["_id"], "version": version}, {"$set": body}).matched_count
        except DuplicateKeyError:
            raise ServerError("Another server has the name %s. Nothing was changed." % names.short(doc["host"]))
        if not saved:
            raise ServerError("Someone else changed this server while you had it open. Open it again to see their "
                              "changes, then make yours.")

    def update(self, doc: dict, template: dict, form, is_admin: bool, user: str, choices: dict) -> List[str]:
        try:
            version = int(form.get("version", ""))
        except ValueError:
            raise ServerError("Open the server again, then make your changes.")
        changed = self.apply(doc, template, form, is_admin, choices)
        self._save(doc, template, user, version)
        return changed

    def reread(self, doc: dict, template: dict, data: dict, user: str) -> None:
        """Store a new reading. Edited values and the choice of rows stay."""
        now = identity(template, data, doc["url"])
        if now["ip"] and now["ip"] != doc["ip"]:
            raise ServerError("That address now answers as %s (%s), not %s. Nothing was changed."
                              % (names.short(now["host"]) or "another host", now["ip"], doc["ip"]))
        if now["host"] and names.short(now["host"]).lower() != names.short(doc["host"]).lower():
            self.check_free(now["host"], "", doc["_id"])
            doc["name_key"] = names.short(now["host"]).lower()
        version = doc["version"]
        for f in template["fields"]:
            # Rows were never chosen for a list the template gained later: keep what is there now.
            if f["kind"] == "list" and f["keep"] and f["id"] not in doc["keep"]:
                doc["keep"][f["id"]] = [r["key"] for r in shape.list_rows(f, data)]
            if f["keep"] and shape.is_services(f):
                self._new_services(doc, f, data)
        doc["reading"], doc["last_read_at"], doc["last_error"] = json.dumps(data), utcnow(), ""
        if now["host"]:
            doc["host"] = now["host"]
        if not doc.get("nat_edited"):
            doc["nat_ip"] = now["nat_ip"]
        self._save(doc, template, user, version)

    def terminate(self, doc: dict, user: str) -> bool:
        """Everything about the server stays. Edge no longer reads the host. False when it already was terminated."""
        change = {"$set": {"terminated": {"at": utcnow(), "by": user}, "last_error": ""}, "$inc": {"version": 1}}
        return bool(self.col.update_one({"_id": doc["_id"], "terminated": None}, change).matched_count)

    def restore(self, doc: dict) -> bool:
        change = {"$unset": {"terminated": 1}, "$inc": {"version": 1}}
        return bool(self.col.update_one({"_id": doc["_id"], "terminated": {"$ne": None}}, change).matched_count)

    def read_failed(self, doc: dict, message: str) -> None:
        self.col.update_one({"_id": doc["_id"]}, {"$set": {"last_error": message[:300]}})

    def remove(self, doc: dict) -> None:
        self.col.delete_one({"_id": doc["_id"]})
        self.db.notes.delete_many({"server_id": doc["_id"]})
        Documents(self.db).remove_all(doc)
