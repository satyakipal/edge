"""The search box at the top: servers, their services and details, domains, notes, documents and, for a Super Admin, the rest."""
import re
from typing import List

from flask import url_for

from . import names, shape
from .documents import Documents, matching
from .domains import Domains

MOST = 25        # results shown in one group
SERVERS = 300    # servers looked into


def words(q: str) -> List[str]:
    return q.lower().split()[:8]


def run(db, q: str, admin: bool) -> List[dict]:
    """[{"title", "items": [{"title", "sub", "url"}], "more"}], without empty groups."""
    terms = words(q)
    if not terms:
        return []
    groups = {t: [] for t in ("Servers", "Services and ports", "All services", "Server details", "Domains", "Documents", "Notes", "Administration")}
    templates = {t["_id"]: t for t in db.templates.find()}
    text = "search_all" if admin else "search"  # what else runs on a host is for a Super Admin only

    def hit(own: str, server: str = "") -> bool:
        own, both = own.lower(), (own + " " + server).lower()
        return all(t in both for t in terms) and any(t in own for t in terms)

    for s in db.servers.find({"$and": matching(terms, text)}).sort("host_lower", 1).limit(SERVERS):
        name, whole = names.label(s), s["host"] + " " + s["ip"]
        link = lambda tab="": url_for("servers.view", server_id=s["_id"], _anchor=tab or None)
        about = [s["server_type"], s["sub_type"], s["environment"], s["owner_team"]]
        if hit(" ".join([whole, s["nat_ip"]] + about)):
            groups["Servers"].append({"title": name, "url": link(), "sub": ", ".join(filter(None, [
                "Terminated" if s.get("terminated") else "", s["ip"], "NAT " + s["nat_ip"] if s["nat_ip"] else ""] + about))})
        template = templates.get(s["template_id"])
        if not template:
            continue
        for n, tab in enumerate(shape.display(s, template), 1):
            for _, items in tab["groups"]:
                for it in items:
                    if hit("%s %s" % (it["field"]["label"], it["text"]) if it["raw"] else "", whole):
                        groups["Server details"].append({"title": "%s: %s" % (it["field"]["label"], it["text"]), "sub": name, "url": link("tab-%d" % n)})
            for lst in tab["lists"]:
                group = "Services and ports" if shape.is_services(lst["field"]) else "Server details"
                for r in lst["kept"]:
                    if hit(_text(r), whole):
                        groups[group].append({"title": _text(r, 1), "url": link("tab-%d" % n), "sub": ", ".join(filter(None, [
                            name, lst["field"]["label"] if group == "Server details" else "", _text(r, 0, 1)]))})
        every = shape.all_services(s, template) if admin else None
        for r in every["rows"] if every else []:
            if not r["keep"] and hit(_text(r), whole):
                groups["All services"].append({"title": _text(r, 1), "sub": ", ".join([name, _text(r, 0, 1)]), "url": link("tab-all")})

    for d in Domains(db).find(terms):
        groups["Domains"].append({"title": d["address"], "sub": ", ".join(filter(None, [d["environment"], d["note"], d["expiry"]["text"]])),
                                  "url": url_for("domains.view", domain_id=d["_id"])})
    for d in Documents(db).find(terms, limit=MOST * 4):
        groups["Documents"].append({"title": d["name"], "sub": "%s, %s" % (names.label(d["server"]), d["file_name"]),
                                    "url": url_for("servers.view", server_id=d["server_id"], _anchor="tab-documents")})
    pattern = [{"text": {"$regex": re.escape(t), "$options": "i"}} for t in terms]
    for n in db.notes.find({"$and": pattern}).sort("at", -1).limit(MOST * 4):
        server = db.servers.find_one({"_id": n["server_id"]}, {"host": 1, "ip": 1})
        if server:
            groups["Notes"].append({"title": _around(n["text"], terms[0]), "sub": "%s, %s" % (names.label(server), n["by_name"]),
                                    "url": url_for("servers.view", server_id=n["server_id"], _anchor="tab-notes")})
    if admin:
        for t in templates.values():
            if hit(t["name"]):
                groups["Administration"].append({"title": t["name"], "sub": "Server template", "url": url_for("admin.template", template_id=t["_id"])})
        for u in db.users.find({}, {"username": 1, "display_name": 1}):
            if hit("%s %s" % (u["username"], u.get("display_name") or "")):
                groups["Administration"].append({"title": u.get("display_name") or u["username"], "sub": "User " + u["username"], "url": url_for("admin.users")})
    return [{"title": t, "items": items[:MOST], "more": len(items) - MOST} for t, items in groups.items() if items]


def _text(row: dict, first: int = 0, start: int = 0) -> str:
    """The values of a row: all, only the first ones, or the ones after them."""
    cells = row["cells"][start:first or None]
    return ", ".join(c["text"] for c in cells if c["raw"])


def _around(text: str, term: str) -> str:
    text = " ".join(text.split())
    at = max(0, text.lower().find(term) - 60)
    return ("\u2026" if at else "") + text[at:at + 160] + ("\u2026" if len(text) > at + 160 else "")
