"""Host scripts before 1.3 listed every service, with Java services in a second list.

Edge now has one list of Java, Python, Node.js, Nginx and Geth services. This turns old readings, and the
templates and servers saved from them, into the new form. Hosts that still run an older script keep working.
"""
import json
import re
from pathlib import Path
from typing import Dict, List

from pymongo.errors import DuplicateKeyError

from . import shape

SERVICES, JAVA = shape.field_id(["services"]), shape.field_id(["java"])
FORMAT = 3  # 2: one services list. 3: short names, text for the search at the top, and clearer memory headings
OLD_LABELS = {"xms_mb": "Minimum (Xms)", "xmx_mb": "Maximum (Xmx)", "memory_used_mb": "Memory used"}
OLD_SERVICE = {"name", "port", "listens_on", "status", "user", "unit"}
OLD_JAVA = {"name", "xms_mb", "xmx_mb", "memory_used_mb", "user", "ports", "pid"}
NAMES = [(r"^nginx$", "Nginx"), (r"^geth$", "Geth"), (r"^(node|nodejs)$", "Node.js"), (r"^(python[\d.]*|gunicorn|uwsgi)$", "Python")]


def is_old(data) -> bool:
    """A reading of the Edge host script, from before version 1.3."""
    return (isinstance(data, dict) and isinstance(data.get("agent"), dict) and "read_at" in data["agent"]
            and isinstance(data.get("java"), list) and isinstance(data.get("services"), list)
            and all(isinstance(r, dict) and "type" not in r for r in data["services"] + data["java"]))


def reading(data):
    """The reading in the new form, with system services apart from the rest."""
    if not is_old(data):
        return data
    rows = [dict({k: r.get(k) for k in ("name", "ports", "xms_mb", "xmx_mb", "memory_used_mb", "user", "pid")},
                 type="Java", listens_on="") for r in data["java"]]
    java = {r["name"] for r in rows}
    found: Dict[tuple, dict] = {}
    others: Dict[str, dict] = {}
    for r in data["services"]:
        name = str(r.get("name") or "")
        kind = next((k for pattern, k in NAMES if re.match(pattern, name)), "")
        if name in java:
            continue
        row = {"name": name, "type": kind or "Other", "ports": "", "xms_mb": None, "xmx_mb": None,
               "memory_used_mb": None, "user": r.get("user"), "listens_on": "", "pid": None}
        row = found.setdefault((name, kind), row) if kind else others.setdefault(name, row)
        if r.get("port"):
            row["ports"] = ", ".join(filter(None, (row["ports"], str(r["port"]))))
    out = {k: v for k, v in data.items() if k != "java"}
    out["from_old_script"] = True
    out["services"] = rows + list(found.values())
    pairs = {(str(r.get("name") or ""), str(r["unit"])) for r in data["services"] if r.get("unit")}
    names, units = [n for n, _ in pairs], [u for _, u in pairs]
    # A systemd service names a program only when it runs nothing else.
    out[shape.UNITS_OF] = {n: u for n, u in sorted(pairs) if names.count(n) == 1 and units.count(u) == 1}
    out[shape.OTHER] = list(others.values())
    return out


def _new_field() -> dict:
    sample = json.loads(Path(__file__).with_name("sample_reading.json").read_text(encoding="utf-8"))
    return next(f for f in shape.discover(sample) if f["id"] == SERVICES)


def template(doc: dict) -> dict:
    """The template with one services list. Ticks and labels that people chose stay."""
    fields = {f["id"]: f for f in doc["fields"]}
    old, java = fields.get(SERVICES), fields.get(JAVA)
    if not (old and java and old["kind"] == java["kind"] == "list" and {c["key"] for c in old["columns"]} <= OLD_SERVICE
            and {c["key"] for c in java["columns"]} <= OLD_JAVA):
        return doc
    new = _new_field()
    before = {("ports" if c["key"] == "port" else c["key"]): c for c in java["columns"] + old["columns"]
              if c["key"] != "ports"}
    for c in new["columns"]:
        if c["key"] in before and c["key"] not in ("listens_on", "pid"):
            mine = before[c["key"]]
            c.update(keep=mine["keep"], table=mine["table"], label=mine["label"] if c["key"] != "ports" else c["label"])
    new.update(label=old["label"], tab=old["tab"], group=old["group"], keep=old["keep"] or java["keep"],
               table=old["table"] or java["table"])
    return dict(doc, fields=[new if f["id"] == SERVICES else f for f in doc["fields"] if f["id"] != JAVA])


def _relabel(fields: List[dict]) -> List[dict]:
    """New memory headings, except where a Super Admin typed their own."""
    for c in (c for f in fields if f["id"] == SERVICES and f["kind"] == "list" for c in f["columns"]):
        if c["label"] == OLD_LABELS.get(c["key"]):
            c["label"] = shape.LABELS[c["key"]]
    return fields


def _old_keys(rows: List[dict], keys) -> Dict[str, dict]:
    field = {"path": ["rows"], "row_key": keys, "columns": []}
    return {r["key"]: row for r, row in zip(shape.list_rows(field, {"rows": rows}), rows)}


def server(doc: dict) -> dict:
    """The server with its saved reading, chosen rows and edits in the new form."""
    data = json.loads(doc.get("reading") or "{}")
    keep, edits = dict(doc.get("keep") or {}), dict(doc.get("row_edits") or {})
    manual, doc = dict(doc.get("manual_rows") or {}), dict(doc)
    col = shape.column_id
    if manual.get(SERVICES) or manual.get(JAVA):  # typed by people, so nothing is left out
        rows = [{col(k): r.get(col(k), "") for k in ("name", "ports", "xms_mb", "xmx_mb", "memory_used_mb", "user")}
                for r in manual.pop(JAVA, [])]
        for r in rows:
            r[col("type")] = "Java"
        for r in manual.get(SERVICES, []):
            twin = next((x for x in rows if x[col("name")] and x[col("name")] == r.get(col("name"))), None)
            if not twin:
                rows.append({col("name"): r.get(col("name"), ""), col("ports"): r.get(col("port"), ""),
                             col("user"): r.get(col("user"), "")})
            elif not twin[col("ports")]:
                twin[col("ports")] = r.get(col("port"), "")
        manual[SERVICES] = rows
        doc["manual_rows"] = manual
    if is_old(data):
        new = reading(data)
        field = _new_field()
        fresh = {r["key"]: row for r, row in zip(shape.list_rows(field, new), new["services"])}
        services, java = _old_keys(data["services"], ["name", "port"]), _old_keys(data["java"], ["name"])
        names = {r["name"] for r in services.values()} | {r["name"] for r in java.values()}
        chosen = {r["name"] for k, r in services.items() if SERVICES not in keep or k in keep[SERVICES]}
        chosen |= {r["name"] for k, r in java.items() if JAVA not in keep or k in keep[JAVA]}
        if SERVICES in keep or JAVA in keep:
            keep[SERVICES] = [k for k, r in fresh.items() if r["name"] in chosen]
        keep.pop(JAVA, None)
        moved: Dict[str, dict] = {}
        for source, rows in ((edits.pop(SERVICES, {}), services), (edits.pop(JAVA, {}), java)):
            for key, cells in source.items():
                target = next((k for k, r in fresh.items() if key in rows and r["name"] == rows[key]["name"]), None)
                kept = {c: v for c, v in cells.items() if c in {x["id"] for x in field["columns"]}}
                if target and kept:
                    moved.setdefault(target, {}).update(kept)
        if moved:
            edits[SERVICES] = moved
        # The next reading of a newer script can name services that this one could not tell apart.
        doc.update(reading=json.dumps(new), keep=keep, row_edits=edits, seen="{}",
                   old_services={"chosen": sorted(chosen), "names": sorted(names)})
    return doc


def new_rows(doc: dict, field: dict, data: dict) -> None:
    """At the first reading of a newer host script: keep what was kept by name, and what the old one never showed."""
    old = doc.get("old_services")
    if not old or field["id"] != SERVICES or data.get("from_old_script"):
        return
    keep = doc["keep"].setdefault(SERVICES, [])
    before = json.loads(doc.get("reading") or "{}")
    unticked = {row["name"] for r, row in zip(shape.list_rows(field, before), before.get("services") or [])
                if r["key"] not in keep}
    for r, row in zip(shape.list_rows(field, data), data["services"]):
        if r["key"] not in keep and row["name"] not in unticked and (row["name"] in old["chosen"] or row["name"] not in old["names"]):
            keep.append(r["key"])
    doc["old_services"] = None


def run(db) -> None:
    """At every start. Does nothing once all is in the new form."""
    from .servers import Servers

    for t in db.templates.find({"format": {"$ne": FORMAT}}):
        db.templates.update_one({"_id": t["_id"], "format": {"$ne": FORMAT}},
                                {"$set": {"fields": _relabel(template(t)["fields"]), "format": FORMAT}})
    templates = {t["_id"]: t for t in db.templates.find()}
    for s in db.servers.find({"format": {"$ne": FORMAT}}):
        if s["template_id"] in templates:
            s = server(s) if s.get("format", 0) < 2 else s
            Servers._finish(s, templates[s["template_id"]])
        s["format"] = FORMAT
        body = {k: v for k, v in s.items() if k != "_id"}
        db.servers.update_one({"_id": s["_id"], "format": {"$ne": FORMAT}}, {"$set": body})
    # The oldest server with a name holds it. Others that share it stay as they are, and the list points them out.
    for s in db.servers.find({"name_key": None, "short_lower": {"$gt": ""}}, {"short_lower": 1}).sort("_id", 1):
        try:
            db.servers.update_one({"_id": s["_id"], "short_lower": s["short_lower"]}, {"$set": {"name_key": s["short_lower"]}})
        except DuplicateKeyError:
            pass
