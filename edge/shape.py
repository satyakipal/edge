"""Turns any JSON reading into fields a Super Admin can choose from, and back into screens.

A template field looks like this (ids are hashes, so odd JSON names never reach MongoDB as keys):

  {"id": "f3a…", "source": "host", "path": ["cpu", "used_percent"], "kind": "value", "label": "Used",
   "unit": "%", "tab": "General info", "group": "CPU", "keep": True, "table": True}

kind "list" fields also have "columns" [{"id", "key", "label", "unit", "keep", "table"}] and "row_key", the
columns that tell one row from another between readings. source "own" fields are typed by people.
"""
import hashlib
import json
import re
from typing import Any, Dict, List, Optional

GENERAL = "General info"
GENERAL_GROUPS = {"host": "Host", "system": "Host", "os": "Host", "cpu": "CPU", "memory": "Memory", "mem": "Memory"}
MAX_FIELDS, MAX_ROWS, MAX_DEPTH = 400, 500, 6
HOT = 80  # percent; above this the list shows amber

LABELS = {
    "os": "Operating system", "cores": "Total CPU (cores)", "model": "CPU model", "load_1m": "Load, 1 minute",
    "load_5m": "Load, 5 minutes", "load_15m": "Load, 15 minutes", "uptime_days": "Running for",
    "xms_mb": "Minimum (Xms)", "xmx_mb": "Maximum (Xmx)", "memory_used_mb": "Memory used", "mac": "MAC address",
    "mount": "Mounted at", "listens_on": "Listens on", "user": "Runs as", "pid": "Process id", "ip": "IP address",
    "nat_ip": "NAT IP", "hostname": "Host name", "swap_total_gb": "Total swap", "swap_used_gb": "Swap used",
    "total_gb": "Total memory", "used_gb": "Used", "available_gb": "Available", "size_gb": "Size",
}
TITLES = {"services": "Services and ports", "java": "Java services", "cpu": "CPU"}
UNITS = [("_percent", "%"), ("_pct", "%"), ("_gb", "GB"), ("_mb", "MB"), ("_mbps", "Mbps"), ("_days", "days")]
OFF = {("agent",)}                       # groups that start unticked
COLUMNS_OFF = {"pid", "mac", "unit"}     # list columns that start unticked
IN_TABLE = {("host", "os"), ("cpu", "used_percent"), ("cpu", "cores"), ("cpu", "load_1m"),
            ("memory", "used_percent"), ("memory", "used_gb"), ("memory", "total_gb"),
            ("disks",), ("services",), ("java",)}
COLUMNS_IN_TABLE = {"mount", "used_percent", "name", "port", "xms_mb", "xmx_mb"}
ROW_KEYS = ("name", "port", "mount", "interface", "path", "id")
HOST_NAMES = ("hostname", "host_name", "fqdn", "nodename", "host", "server_name", "server", "name")
IP_NAMES = ("ip", "ip_address", "ipaddress", "primary_ip", "ipv4", "address")
NAT_NAMES = ("nat_ip", "natip", "nat", "public_ip", "external_ip")


def _hash(value: Any, size: int) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()[:size]


def field_id(path: List[str]) -> str:
    return "f" + _hash(path, 12)


def column_id(key: str) -> str:
    return "c" + _hash(key, 8)


def _words(key: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).replace("_", " ").replace("-", " ").strip() or key
    return text[:1].upper() + text[1:]


def label_and_unit(key: str) -> tuple:
    low, unit = key.lower(), ""
    stem = key
    for suffix, name in UNITS:
        if low.endswith(suffix):
            stem, unit = key[:-len(suffix)], name
            break
    return LABELS.get(low) or _words(stem), unit


def discover(data: Dict[str, Any]) -> List[dict]:
    """Every field in a reading, with a sensible first choice of label, tab and ticks."""
    out: List[dict] = []

    def add(path, value):
        if len(out) >= MAX_FIELDS:
            return
        top, key = path[0], path[-1]
        keep = tuple(path[:1]) not in OFF
        base = {"id": field_id(path), "source": "host", "path": list(path), "keep": keep,
                "table": tuple(path) in IN_TABLE}
        if isinstance(value, list):
            title = TITLES.get(key.lower()) or _words(key)
            out.append(dict(base, kind="list", label=title, unit="", tab=title, group=title, **_columns(value)))
            return
        label, unit = label_and_unit(key)
        if len(path) > 2:
            label = "%s %s" % (_words(path[-2]), label[:1].lower() + label[1:])
        if len(path) == 1:
            tab, group = GENERAL, "Host"
        elif top.lower() in GENERAL_GROUPS:
            tab, group = GENERAL, GENERAL_GROUPS[top.lower()]
        else:
            tab = group = TITLES.get(top.lower()) or _words(top)
        out.append(dict(base, kind="value", label=label, unit=unit, tab=tab, group=group))

    def walk(node, path):
        for key, value in node.items():
            here = path + [str(key)]
            if isinstance(value, dict) and len(here) < MAX_DEPTH:
                walk(value, here)
            else:
                add(here, value)

    walk(data, [])
    order = {"Host": 0, "CPU": 1, "Memory": 2}
    out.sort(key=lambda f: (f["tab"] != GENERAL, order.get(f["group"], 9) if f["tab"] == GENERAL else 0))
    return out


def _columns(rows: List[Any]) -> dict:
    keys: List[str] = []
    for row in rows[:MAX_ROWS]:
        for key in (row if isinstance(row, dict) else {"value": row}):
            if str(key) not in keys:
                keys.append(str(key))
    cols = []
    for key in keys[:40]:
        label, unit = label_and_unit(key)
        cols.append({"id": column_id(key), "key": key, "label": label, "unit": unit,
                     "keep": key.lower() not in COLUMNS_OFF, "table": key.lower() in COLUMNS_IN_TABLE})
    if cols and not any(c["table"] for c in cols):
        cols[0]["table"] = True
    return {"columns": cols, "row_key": [k for k in keys if k.lower() in ROW_KEYS] or keys[:1]}


def guess_identity(fields: List[dict]) -> Dict[str, str]:
    """Which fields hold the host name, IP address and NAT IP."""
    values = sorted((f for f in fields if f["kind"] == "value"), key=lambda f: len(f["path"]))

    def find(names):
        for name in names:
            for f in values:
                if f["path"][-1].lower() == name:
                    return f["id"]
        return ""

    return {"host": find(HOST_NAMES), "ip": find(IP_NAMES), "nat_ip": find(NAT_NAMES)}


def merge(old: List[dict], found: List[dict]) -> List[dict]:
    """Fields of a template after a new reading: choices stay, new fields arrive unticked."""
    have = {f["id"]: f for f in old}
    out = [dict(f) for f in old]
    for f in found:
        mine = have.get(f["id"])
        if mine is None:
            out.append(dict(f, keep=False, table=False))
        elif f["kind"] == "list" and mine["kind"] == "list":
            ids = {c["id"] for c in mine["columns"]}
            extra = [dict(c, keep=False, table=False) for c in f["columns"] if c["id"] not in ids]
            target = next(o for o in out if o["id"] == f["id"])
            target["columns"] = mine["columns"] + extra
            target["row_key"] = mine["row_key"] or f["row_key"]
    return out


# ---- reading values ----
def pick(data: Any, path: List[str]) -> Any:
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return None
        data = data[key]
    return data


def plain(value: Any) -> Any:
    """A single value for a cell: nested JSON becomes short text."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:300]
    return value


def list_rows(field: dict, data: Any) -> List[dict]:
    """[{"key", "cells": {column id: value}}] of a list field in a reading."""
    rows = pick(data, field["path"])
    out, seen = [], {}
    for row in (rows if isinstance(rows, list) else [])[:MAX_ROWS]:
        row = row if isinstance(row, dict) else {"value": row}
        key = _hash([plain(row.get(k)) for k in field["row_key"]], 12)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            key = "%s_%d" % (key, seen[key])
        out.append({"key": key, "cells": {c["id"]: plain(row.get(c["key"])) for c in field["columns"]}})
    return out


def number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def raw_text(value: Any) -> str:
    """The value as it appears in an input box."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def text(value: Any, unit: str = "") -> str:
    """The value as people read it."""
    shown = raw_text(value)
    if not shown:
        return "Not set"
    num = number(value)
    if not unit or num is None:
        return shown
    if unit == "MB" and num >= 1024:
        return "%s GB" % raw_text(round(num / 1024, 1))
    return shown + ("%" if unit == "%" else " " + unit)


def is_hot(value: Any, unit: str) -> bool:
    num = number(value)
    return unit == "%" and num is not None and num > HOT


def display(server: dict, template: dict) -> List[dict]:
    """The tabs of one server. Edited values win, and carry what the host said."""
    data = json.loads(server.get("reading") or "{}")
    seen = json.loads(server.get("seen") or "{}")
    manual = server.get("source") == "manual"
    edits, row_edits, keep = server.get("edits") or {}, server.get("row_edits") or {}, server.get("keep") or {}
    identity = set(filter(None, (template.get("identity") or {}).values()))
    tabs: Dict[str, dict] = {GENERAL: {"name": GENERAL, "groups": {}, "lists": []}}
    for f in template["fields"]:
        if not f["keep"] or f["id"] in identity:
            continue
        tab = tabs.setdefault(f["tab"], {"name": f["tab"], "groups": {}, "lists": []})
        if f["kind"] == "value":
            said = None if manual or f["source"] == "own" else plain(pick(data, f["path"]))
            edited = f["id"] in edits
            value = edits[f["id"]] if edited else said
            tab["groups"].setdefault(f["group"], []).append({
                "field": f, "value": value, "raw": raw_text(value), "text": text(value, f["unit"]),
                "hot": is_hot(value, f["unit"]), "edited": edited and not manual and f["source"] == "host",
                "host_text": text(said, f["unit"])})
            continue
        cols = [c for c in f["columns"] if c["keep"]]
        rows = []
        if manual:
            source = [{"key": str(i), "cells": r} for i, r in enumerate((server.get("manual_rows") or {}).get(f["id"], []))]
            kept = None
        else:
            source = list_rows(f, data)
            kept = keep.get(f["id"])
            now = {r["key"] for r in source}
            for key in kept or []:
                if key not in now:
                    source.append({"key": key, "cells": (seen.get(f["id"]) or {}).get(key, {}), "missing": True})
        changed = row_edits.get(f["id"]) or {}
        for r in source:
            cells = []
            for c in cols:
                said = r["cells"].get(c["id"])
                mine = changed.get(r["key"]) or {}
                value = mine.get(c["id"], said)
                cells.append({"column": c, "value": value, "raw": raw_text(value), "text": text(value, c["unit"]),
                              "hot": is_hot(value, c["unit"]), "edited": c["id"] in mine,
                              "host_text": text(said, c["unit"])})
            rows.append({"key": r["key"], "cells": cells, "missing": bool(r.get("missing")),
                         "keep": kept is None or r["key"] in kept})
        tab["lists"].append({"field": f, "columns": cols, "rows": rows, "kept": [r for r in rows if r["keep"]]})
    return [dict(t, groups=list(t["groups"].items())) for t in tabs.values()]


def is_services(field: dict) -> bool:
    return field["kind"] == "list" and field["path"] == ["services"]


def is_java(field: dict) -> bool:
    return field["kind"] == "list" and field["path"] == ["java"]


def _joined(fields: List[dict]) -> bool:
    """Whether Java services show inside the services column, instead of in a column of their own."""
    shown = [f for f in fields if f["keep"] and f["table"]]
    return any(is_services(f) for f in shown) and any(is_java(f) for f in shown)


def table_groups(templates: List[dict]) -> List[str]:
    """Column headings the server list needs for these templates, in order."""
    out: List[str] = []
    for t in templates:
        identity = set(filter(None, (t.get("identity") or {}).values()))
        joined = _joined(t["fields"])
        for f in t["fields"]:
            name = f["label"] if f["kind"] == "list" else f["group"]
            if f["keep"] and f["table"] and f["id"] not in identity and name not in out and not (joined and is_java(f)):
                out.append(name)
    return out


def _by_key(row: dict) -> Dict[str, dict]:
    return {c["column"]["key"]: c for c in row["cells"]}


def _heap(cells: Dict[str, dict]) -> str:
    """'Min 1 GB, max 4 GB' from the ticked columns of a Java service."""
    parts = ["%s %s" % (word, cells[key]["text"][:1].lower() + cells[key]["text"][1:])
             for word, key in (("min", "xms_mb"), ("max", "xmx_mb")) if key in cells and cells[key]["column"]["table"]]
    joined = ", ".join(parts)
    return joined[:1].upper() + joined[1:]


def _row_line(row: dict, skip=()) -> dict:
    cells = [c for c in row["cells"] if c["column"]["table"] and c["column"]["key"] not in skip]
    return {"label": "", "text": " ".join(c["text"] for c in cells if c["value"] not in (None, "")),
            "hot": any(c["hot"] for c in cells)}


def service_lines(services: dict, java: dict) -> List[dict]:
    """Every kept service with its ports, and the memory of those that are Java services."""
    heaps = [(_by_key(r), r) for r in java["rows"]]
    lines: Dict[tuple, dict] = {}
    used = set()
    for r in services["kept"]:
        cells = _by_key(r)
        name, port = (cells[k]["raw"] if k in cells else "" for k in ("name", "port"))
        found = None
        for mine, jrow in heaps:
            ports = re.findall(r"\d+", mine["ports"]["raw"]) if "ports" in mine else [port]
            if name and "name" in mine and mine["name"]["raw"] == name and port in ports:
                found = jrow
                used.add(jrow["key"])
                break
        rest = _row_line(r, ("port",))
        line = lines.setdefault((rest["text"], found["key"] if found else ""),
                                dict(rest, ports=[], sub=_heap(_by_key(found)) if found else ""))
        if port and cells["port"]["column"]["table"]:
            line["ports"].append(port)
    for r in java["kept"]:  # chosen under Java services, but not found among the services above
        if r["key"] not in used:
            cells = _by_key(r)
            ports = cells["ports"]["raw"] if "ports" in cells else ""
            lines[("", r["key"])] = dict(_row_line(r, ("ports", "xms_mb", "xmx_mb")), sub=_heap(cells),
                                         ports=[ports] if ports else [])
    return [dict(l, text=" ".join(filter(None, (l["text"], ", ".join(l["ports"])))) or "Not set") for l in lines.values()]


def table_cells(tabs: List[dict]) -> Dict[str, dict]:
    """{heading: {"rows": bool, "lines": [...]}} for one server in the list. Lists show every kept row."""
    out: Dict[str, dict] = {}
    lists = [l for tab in tabs for l in tab["lists"]]
    joined = _joined([l["field"] for l in lists])
    java = next((l for l in lists if is_java(l["field"])), None) if joined else None
    for tab in tabs:
        for group, items in tab["groups"]:
            for it in items:
                if it["field"]["table"]:
                    out.setdefault(group, {"rows": False, "lines": []})["lines"].append(
                        {"label": it["field"]["label"], "text": it["text"], "hot": it["hot"],
                         "number": number(it["value"]) is not None})
        for lst in tab["lists"]:
            if not lst["field"]["table"] or lst is java:
                continue
            if java and is_services(lst["field"]):
                lines = service_lines(lst, java)
            else:
                lines = []
                for r in lst["kept"]:
                    line = _row_line(r, ("xms_mb", "xmx_mb"))
                    lines.append(dict(line, text=line["text"] or "Not set", sub=_heap(_by_key(r))))
            out[lst["field"]["label"]] = {"rows": True, "lines": lines}
    return out
