"""One server as a PDF or Excel file."""
import io
import re
from typing import Dict, List

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import pdf, shape, timefmt

_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # Excel files cannot hold these
TYPES = {"pdf": ("PDF", "application/pdf"),
         "xlsx": ("Excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}


def status(server: dict) -> str:
    gone = server.get("terminated")
    return "Terminated on %s" % timefmt.fmt(gone["at"]) if gone else "Active"


def core_rows(server: dict) -> List[tuple]:
    return [("Host name", server["host"]), ("IP address", server["ip"]), ("NAT IP", server["nat_ip"] or "Not set"),
            ("Server type", server["server_type"] or "Not set"), ("Server sub type", server["sub_type"] or "Not set"),
            ("Environment", server["environment"] or "Not set"), ("Owner team", server["owner_team"] or "Not set"),
            ("Last read", timefmt.fmt(server.get("last_read_at")) or "Entered manually"), ("Status", status(server))]


def safe(text: str) -> str:
    """Text for a file name."""
    return "-".join("".join(c if c.isalnum() or c in "-_." else " " for c in text).split())[:80]


def file_name(server: dict, kind: str) -> str:
    return "edge-%s.%s" % (safe(server["host"]) or "server", kind)


def build(kind: str, server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    if kind == "pdf":
        return pdf.build(server, core_rows(server), tabs, notes)
    return _excel(server, tabs, notes)


class _Book:
    """An Excel file. Text is never read as a formula, whatever it starts with."""

    def __init__(self):
        self.book, self.used = Workbook(), set()
        self.head, self.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0E2A47")

    def sheet(self, title: str, rows: List[list], frozen: str = "A2") -> None:
        """One sheet. The first row holds the headings."""
        name = "".join(c for c in title if c not in "[]:*?/\\")[:28].strip("'") or "Sheet"
        base, n = name, 2
        while name.lower() in self.used:
            name, n = "%s %d" % (base[:25], n), n + 1
        ws = self.book.create_sheet() if self.used else self.book.active
        self.used.add(name.lower())
        ws.title = name
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row, 1):
                cell = ws.cell(r, c)
                cell.value = value if isinstance(value, (int, float)) else _NOT_XML.sub("", str(value if value is not None else ""))[:32000]
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                if r == 1:
                    cell.font, cell.fill = self.head, self.fill
                    if cell.value.startswith(shape.LABELS["memory_used_mb"]):
                        cell.comment = Comment(shape.HEAP_NOTE, "Edge", height=110, width=300)
        for c in range(1, len(rows[0]) + 1):
            longest = max(len(str(row[c - 1])) for row in rows if len(row) >= c)
            ws.column_dimensions[get_column_letter(c)].width = min(60, max(12, longest + 2))
        ws.freeze_panes = frozen

    def done(self) -> bytes:
        out = io.BytesIO()
        self.book.save(out)
        return out.getvalue()


def _titled(label: str, unit: str) -> str:
    return "%s (%s)" % (label, unit) if unit else label


def _excel(server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    book = _Book()
    for i, tab in enumerate(tabs):
        rows = [("Field", "Value")] + (core_rows(server) if i == 0 else [])
        for group, items in tab["groups"]:
            rows += [("%s: %s" % (group, it["field"]["label"]) if group != tab["name"] else it["field"]["label"],
                      it["text"]) for it in items]
        if len(rows) > 1:
            book.sheet(tab["name"], rows)
        for lst in tab["lists"]:
            book.sheet(lst["field"]["label"], [[_titled(c["label"], c["unit"]) for c in lst["columns"]]]
                       + [[c["value"] for c in r["cells"]] for r in lst["kept"]])
    if notes:
        book.sheet("Notes", [("When", "Who", "Note")] + [(timefmt.fmt(n["at"]), n["by_name"], n["text"]) for n in notes])
    return book.done()


def domain_list(domains: List[dict]) -> bytes:
    """One row for each domain, with its routing and certificate."""
    heads = ["Domain name", "Note", "Environment", "Expires on", "Days left", "Expiry date", "Issued by", "Public IP", "LB VIP", "LB NAT IP",
             "LB ports", "Server host name", "Backend server IP", "Ports"]
    many = lambda values: ", ".join(v or "-" for v in values)
    book = _Book()
    book.sheet("Domains", [heads] + [
        [d["address"], d["note"], d["environment"], d["expiry"]["on"].strftime("%d %b %Y") if d["expiry"]["on"] else "", d["expiry"]["days"],
         d["expiry"]["how"], d["issuer"], many(i["ip"] + (" (%s)" % i["direction"] if i["direction"] else "") for i in d["public_ips"]),
         d["lb_vip"], d["lb_nat_ip"], d["lb_ports"], many(s["host"] for s in d["servers"]), many(s["ip"] for s in d["servers"]), d["ports"]]
        for d in domains], "B2")
    return book.done()


def server_list(servers: List[tuple]) -> bytes:
    """[(server, its tabs)] as one row for each server, then a sheet for each list, such as Services and ports."""
    heads: Dict[tuple, str] = {}
    lists: Dict[str, dict] = {}
    rows = []
    for server, tabs in servers:
        values = {}
        for tab in tabs:
            for group, items in tab["groups"]:
                for it in items:
                    key = (group, it["field"]["label"], it["field"]["unit"])
                    heads.setdefault(key, "%s: %s" % (group, _titled(key[1], key[2])))
                    values[key] = it["value"]
            for lst in tab["lists"]:
                mine = lists.setdefault(lst["field"]["label"], {"heads": [], "rows": []})
                titles = [_titled(c["label"], c["unit"]) for c in lst["columns"]]
                mine["heads"] += [t for t in titles if t not in mine["heads"]]
                mine["rows"] += [(server, dict(zip(titles, (c["value"] for c in r["cells"])))) for r in lst["kept"]]
        rows.append((server, values))
    book = _Book()
    book.sheet("Servers", [["Server", "IP address", "NAT IP", "Server type", "Server sub type", "Environment", "Owner team", "Last read", "Status"]
                           + list(heads.values())]
               + [[s["host"], s["ip"], s["nat_ip"], s["server_type"], s["sub_type"], s["environment"], s["owner_team"],
                   timefmt.fmt(s.get("last_read_at")) or "Entered manually", status(s)] + [values.get(k) for k in heads] for s, values in rows], "B2")
    for title, lst in lists.items():
        book.sheet(title, [["Server", "IP address", "Environment", "Status"] + lst["heads"]]
                   + [[s["host"], s["ip"], s["environment"], status(s).split(" ")[0]] + [cells.get(h) for h in lst["heads"]] for s, cells in lst["rows"]], "B2")
    return book.done()
