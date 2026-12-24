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
OTHER = "other_services"   # what else runs on a host; only the All services tab shows it
UNITS_OF = "service_units"   # {service name: systemd service}, kept from older host scripts
CONFIG_FILE = re.compile(r"\.(ya?ml|properties|xml|conf|cfg|json)$", re.I)
HOT = 80  # percent; above this the list shows amber

LABELS = {
    "os": "Operating system", "cores": "Total CPU (cores)", "model": "CPU model", "load_1m": "Load, 1 minute",
    "load_5m": "Load, 5 minutes", "load_15m": "Load, 15 minutes", "uptime_days": "Running for",
    "xms_mb": "Min heap", "xmx_mb": "Max heap", "memory_used_mb": "Total memory used", "mac": "MAC address",
    "mount": "Mounted at", "listens_on": "Listens on", "user": "Runs as", "pid": "Process id", "ip": "IP address",
    "nat_ip": "NAT IP", "hostname": "Host name", "swap_total_gb": "Total swap", "swap_used_gb": "Swap used",
    "total_gb": "Total memory", "used_gb": "Used", "available_gb": "Available", "size_gb": "Size",
}
HEAP_NOTE = "Total memory used is the whole process, not only the Java heap, so it can be above the max heap."
TITLES = {"services": "Services and ports", "cpu": "CPU"}
UNITS = [("_percent", "%"), ("_pct", "%"), ("_gb", "GB"), ("_mb", "MB"), ("_mbps", "Mbps"), ("_days", "days")]
OFF = {("agent",)}                       # groups that start unticked
COLUMNS_OFF = {"pid", "mac", "unit", "listens_on"}     # list columns that start unticked
IN_TABLE = {("host", "os"), ("cpu", "used_percent"), ("cpu", "cores"), ("cpu", "load_1m"),
            ("memory", "used_percent"), ("memory", "used_gb"), ("memory", "total_gb"),
            ("disks",), ("services",)}
COLUMNS_IN_TABLE = {"mount", "used_percent", "name", "type", "port", "ports", "xms_mb", "xmx_mb"}
ROW_KEYS = ("name", "type", "port", "mount", "interface", "path", "id")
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
            if not path and (key in ("from_old_script", UNITS_OF) or key == OTHER and "agent" in data):
                continue  # Edge's own mark, see upgrade.py, and the rest of the services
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
        cells = {c["id"]: plain(row.get(c["key"])) for c in field["columns"]}
        if field["path"] == ["services"] and row.get("type") == "Java" and column_id("name") in cells:
            cells[column_id("name")] = java_name(row, data)  # the key stays, so ticks and edits do too
        out.append({"key": key, "cells": cells})
    return out


def java_name(row: dict, data: dict) -> Any:
    """The host script can take a config file such as bootstrap.yml for the name. Its systemd service or port says more."""
    name = plain(row.get("name"))
    if not isinstance(name, str) or not CONFIG_FILE.search(name):
        return name
    units, ports = data.get(UNITS_OF), str(row.get("ports") or "")
    if isinstance(units, dict) and units.get(name):
        return units[name]
    return "Java on port%s %s" % ("s" if "," in ports else "", ports) if ports else name


def rows_of(field: dict, data: Any, kept: Optional[List[str]]) -> List[dict]:
    """The rows of a list, and for services also what a Super Admin added from the All services tab."""
    rows = list_rows(field, data)
    if kept and is_services(field):
        rows += [r for r in other_rows(field, data) if r["key"] in kept]
    return rows


def other_rows(field: dict, data: Any) -> List[dict]:
    """Services that are not Java, Python, Node.js, Nginx or Geth."""
    return list_rows(dict(field, path=[OTHER]), data)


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
            kept = keep.get(f["id"])
            source = rows_of(f, data, kept)
            now = {r["key"] for r in source}
            for key in kept or []:
                if key not in now:
                    source.append({"key": key, "cells": (seen.get(f["id"]) or {}).get(key, {}), "missing": True})
        changed = row_edits.get(f["id"]) or {}
        for r in source:
            cells = []
            mine = changed.get(r["key"]) or {}
            kind = mine.get(column_id("type"), r["cells"].get(column_id("type")))
            for c in cols:
                said = r["cells"].get(c["id"])
                value = mine.get(c["id"], said)
                # A heap size is only for Java, so other services leave it blank instead of "Not set".
                blank = value in (None, "") and c["key"] in ("xms_mb", "xmx_mb") and kind not in (None, "", "Java")
                cells.append({"column": c, "value": value, "raw": raw_text(value), "text": "" if blank else text(value, c["unit"]),
                              "hot": is_hot(value, c["unit"]), "edited": c["id"] in mine,
                              "host_text": text(said, c["unit"])})
            rows.append({"key": r["key"], "cells": cells, "missing": bool(r.get("missing")),
                         "keep": kept is None or r["key"] in kept})
        tab["lists"].append({"field": f, "columns": cols, "rows": rows, "kept": [r for r in rows if r["keep"]]})
    return [dict(t, groups=list(t["groups"].items())) for t in tabs.values()]


def is_services(field: dict) -> bool:
    return field["kind"] == "list" and field["path"] == ["services"] and any(c["key"] == "type" for c in field["columns"])


def services_field(template: dict) -> Optional[dict]:
    return next((f for f in template["fields"] if f["keep"] and is_services(f)), None)


def all_services(server: dict, template: dict) -> Optional[dict]:
    """Every service of the last reading, for the Super Admin's All services tab. None when there is no such list."""
    field = services_field(template)
    if server.get("source") != "url" or field is None:
        return None
    data = json.loads(server.get("reading") or "{}")
    others = other_rows(field, data)
    every = [r["key"] for r in list_rows(field, data) + others]
    keep = server.get("keep") or {}
    kept = keep.get(field["id"], [])
    wide = dict(server, keep=dict(keep, **{field["id"]: every + [k for k in kept if k not in every]}))
    lst = next(x for tab in display(wide, template) for x in tab["lists"] if x["field"]["id"] == field["id"])
    for r in lst["rows"]:
        r["keep"] = r["key"] in kept
    return dict(lst, complete=OTHER in data)


def table_groups(templates: List[dict]) -> List[str]:
    """Column headings the server list needs for these templates, in order."""
    out: List[str] = []
    for t in templates:
        identity = set(filter(None, (t.get("identity") or {}).values()))
        for f in t["fields"]:
            name = f["label"] if f["kind"] == "list" else f["group"]
            if f["keep"] and f["table"] and f["id"] not in identity and name not in out:
                out.append(name)
    return out


def by_key(row: dict) -> Dict[str, dict]:
    return {c["column"]["key"]: c for c in row["cells"]}


def heap_text(cells: Dict[str, dict]) -> str:
    """'min heap 1 GB, max heap 4 GB' for a Java service, from the columns in `cells`."""
    parts = []
    for word, key in (("min heap", "xms_mb"), ("max heap", "xmx_mb")):
        if key in cells and cells[key]["text"]:
            parts.append("%s %s" % (word, "not set" if cells[key]["value"] in (None, "") else cells[key]["text"]))
    return ", ".join(parts)


def _row_line(row: dict) -> dict:
    """One row of a list, as a line in the server list: 'orders 8080, 8443' above 'Java, min heap 1 GB, max heap 4 GB'."""
    ticked = {k: c for k, c in by_key(row).items() if c["column"]["table"]}
    under = [ticked.pop("type")["text"]] if "type" in ticked and ticked["type"]["value"] else []
    under.append(heap_text({k: ticked.pop(k) for k in ("xms_mb", "xmx_mb") if k in ticked}))
    under = ", ".join(filter(None, under))
    main = " ".join(c["text"] for c in ticked.values() if c["value"] not in (None, ""))
    return {"label": "", "text": main or "Not set", "sub": under[:1].upper() + under[1:],
            "hot": any(c["hot"] for c in ticked.values())}


def table_cells(tabs: List[dict]) -> Dict[str, dict]:
    """{heading: {"rows": bool, "lines": [...]}} for one server in the list. Lists show every kept row."""
    out: Dict[str, dict] = {}
    for tab in tabs:
        for group, items in tab["groups"]:
            for it in items:
                if it["field"]["table"]:
                    out.setdefault(group, {"rows": False, "lines": []})["lines"].append(
                        {"label": it["field"]["label"], "text": it["text"], "hot": it["hot"],
                         "number": number(it["value"]) is not None})
        for lst in tab["lists"]:
            if lst["field"]["table"]:
                out[lst["field"]["label"]] = {"rows": True, "lines": [_row_line(r) for r in lst["kept"]]}
    return out
