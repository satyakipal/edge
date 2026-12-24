"""The Overview tab: CPU, memory, disks and services of one server, from its latest reading."""
from typing import Any, Dict, List, Optional

from . import shape

TYPES = ["Java", "Python", "Node.js", "Nginx", "Geth"]
TOWER = 500       # pixels for the whole memory of the host
SMALLEST = 26     # a small part stays tall enough to read
MOST = 12         # services drawn one by one; smaller ones share a part


def _gb(value: float) -> str:
    return "%d MB" % round(value * 1024) if value < 1 else "%s GB" % shape.raw_text(round(value, 1))


def _values(tabs: List[dict]) -> Dict[tuple, Any]:
    return {tuple(it["field"]["path"]): it["value"] for tab in tabs for _, items in tab["groups"] for it in items
            if it["field"]["source"] == "host"}


def _rows(tabs: List[dict], *path) -> List[Dict[str, dict]]:
    return [shape.by_key(r) for tab in tabs for lst in tab["lists"] if lst["field"]["path"] == list(path)
            for r in lst["kept"] if not r["missing"]]


def build(tabs: List[dict]) -> Optional[dict]:
    """What the tab draws, or None when the server has nothing to draw. Edited values count."""
    values, num = _values(tabs), shape.number
    services = [_service(c) for c in _rows(tabs, "services") if "name" in c]
    services.sort(key=lambda s: (s["order"], -(s["gb"] or 0), s["name"].lower()))
    out = {"cpu": _cpu(values), "memory": _memory(values, services), "services": services,
           "disks": _disks(_rows(tabs, "disks")),
           "types": [(t, _css(t)) for t in TYPES + ["Other"] if any(s["type"] == t for s in services)]}
    return out if any((out["cpu"], out["memory"], out["disks"], services)) else None


def _css(kind: str) -> str:
    return "t-" + kind.lower().replace(".", "") if kind in TYPES else "t-other"


def _service(cells: Dict[str, dict]) -> dict:
    kind = cells["type"]["raw"] if "type" in cells else ""
    used = shape.number(cells["memory_used_mb"]["value"]) if "memory_used_mb" in cells else None
    top = shape.number(cells["xmx_mb"]["value"]) if "xmx_mb" in cells else None
    return {"name": cells["name"]["text"], "type": kind or "Service", "css": _css(kind),
            "order": TYPES.index(kind) if kind in TYPES else len(TYPES),
            "ports": cells["ports"]["raw"] if "ports" in cells else "", "heap": shape.heap_text(cells),
            "gb": used / 1024 if used else None, "max_gb": top / 1024 if top else None}


def _cpu(values) -> Optional[dict]:
    used, cores = shape.number(values.get(("cpu", "used_percent"))), shape.number(values.get(("cpu", "cores")))
    if used is None:
        return None
    used = min(100.0, max(0.0, used))
    busy = used / 100 * cores if cores else None
    load = [(label, shape.raw_text(values[("cpu", key)])) for label, key in
            (("1 minute", "load_1m"), ("5 minutes", "load_5m"), ("15 minutes", "load_15m"))
            if values.get(("cpu", key)) not in (None, "")]
    return {"percent": shape.raw_text(round(used, 1)), "hot": used > shape.HOT, "cores": shape.raw_text(cores) if cores else "",
            "busy": shape.raw_text(round(busy, 1)) if busy is not None else "",
            "blocks": [round(min(1.0, max(0.0, busy - i)) * 100) for i in range(int(cores))] if cores and cores <= 64 else
                      [round(used)], "load": load}


def _memory(values, services: List[dict]) -> Optional[dict]:
    total, used = (shape.number(values.get(("memory", k))) for k in ("total_gb", "used_gb"))
    if not total or used is None:
        return None
    known = sorted((s for s in services if s["gb"]), key=lambda s: -s["gb"])
    drawn, small = known[:MOST], known[MOST:]
    parts = [{"name": s["name"], "note": ", ".join(filter(None, (s["type"], s["heap"]))), "gb": s["gb"], "css": s["css"]}
             for s in services if any(s is d for d in drawn)]
    if small:
        parts.append({"name": "%d smaller services" % len(small), "note": "", "gb": sum(s["gb"] for s in small), "css": "t-other"})
    mine = sum(p["gb"] for p in parts)
    parts.insert(0, {"name": "Free", "note": "", "gb": max(0.0, total - used), "css": "t-free"})
    if used > mine:
        parts.append({"name": "Everything else", "note": "system and services not kept", "gb": used - mine, "css": "t-rest"})
    whole = sum(p["gb"] for p in parts) or 1
    for p in parts:
        p.update(text=_gb(p["gb"]), height=max(SMALLEST, round(p["gb"] / whole * TOWER)))
    java = [s for s in services if s["type"] == "Java" and s["gb"] and s["max_gb"]]
    percent = used / total * 100
    return {"percent": round(percent), "hot": percent > shape.HOT, "used": _gb(used), "total": _gb(total), "parts": parts,
            "java_now": _gb(sum(s["gb"] for s in java)) if java else "",
            "java_max": _gb(sum(s["max_gb"] for s in java)) if java else ""}


def _disks(rows) -> List[dict]:
    out = []
    for c in rows:
        percent = shape.number(c["used_percent"]["value"]) if "used_percent" in c else None
        size = shape.number(c["size_gb"]["value"]) if "size_gb" in c else None
        if percent is None:
            continue
        out.append({"mount": c["mount"]["text"] if "mount" in c else "Disk", "percent": min(100, max(0, round(percent))),
                    "text": c["used_percent"]["text"], "size": _gb(size) if size else "", "gb": size or 0, "hot": c["used_percent"]["hot"]})
    biggest = max((d["gb"] for d in out), default=0) or 1
    for d in out:
        d["width"] = round(1 + 3 * d["gb"] / biggest, 2)  # the biggest disk is four times as wide as a tiny one
    return out
