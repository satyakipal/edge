"""One server as a PDF or Excel file."""
import io
from typing import List

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import pdf, timefmt

TYPES = {"pdf": ("PDF", "application/pdf"),
         "xlsx": ("Excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}


def core_rows(server: dict) -> List[tuple]:
    return [("Host name", server["host"]), ("IP address", server["ip"]), ("NAT IP", server["nat_ip"] or "Not set"),
            ("Server type", server["server_type"] or "Not set"), ("Server sub type", server["sub_type"] or "Not set"),
            ("Environment", server["environment"] or "Not set"), ("Owner team", server["owner_team"] or "Not set"),
            ("Last read", timefmt.fmt(server.get("last_read_at")) or "Entered manually")]


def file_name(server: dict, kind: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in server["host"])[:80] or "server"
    return "edge-%s.%s" % (safe, kind)


def build(kind: str, server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    if kind == "pdf":
        return pdf.build(server, core_rows(server), tabs, notes)
    return _excel(server, tabs, notes)


def _excel(server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    book, used = Workbook(), set()
    head, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0E2A47")

    def sheet(title: str):
        name = "".join(c for c in title if c not in "[]:*?/\\")[:28].strip("'") or "Sheet"
        base, n = name, 2
        while name.lower() in used:
            name, n = "%s %d" % (base[:25], n), n + 1
        used.add(name.lower())
        return book.active if len(used) == 1 else book.create_sheet(), name

    def write(ws, rows, headers=0):
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row, 1):
                cell = ws.cell(r, c)
                cell.value = value if isinstance(value, (int, float)) else str(value if value is not None else "")
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # text that starts with = must never run as a formula
                if r <= headers:
                    cell.font, cell.fill = head, fill
        for c in range(1, max(map(len, rows), default=0) + 1):
            longest = max(len(str(row[c - 1])) for row in rows if len(row) >= c)
            ws.column_dimensions[get_column_letter(c)].width = min(60, max(12, longest + 2))
        if headers:
            ws.freeze_panes = "A2"

    for i, tab in enumerate(tabs):
        rows = [("Field", "Value")] + (core_rows(server) if i == 0 else [])
        for group, items in tab["groups"]:
            rows += [("%s: %s" % (group, it["field"]["label"]) if group != tab["name"] else it["field"]["label"],
                      it["text"]) for it in items]
        if len(rows) > 1:
            ws, ws.title = sheet(tab["name"])
            write(ws, rows, 1)
        for lst in tab["lists"]:
            ws, ws.title = sheet(lst["field"]["label"])
            titles = [c["label"] + (" (%s)" % c["unit"] if c["unit"] else "") for c in lst["columns"]]
            write(ws, [titles] + [[c["value"] for c in r["cells"]] for r in lst["kept"]], 1)
    if notes:
        ws, ws.title = sheet("Notes")
        write(ws, [("When", "Who", "Note")] + [(timefmt.fmt(n["at"]), n["by_name"], n["text"]) for n in notes], 1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
