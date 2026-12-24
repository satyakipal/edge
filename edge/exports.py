"""One server as a PDF or Excel file."""
import io
from typing import List

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import timefmt

PURPLE = (83, 58, 253)
INK = (13, 37, 61)
MUTE = (100, 116, 141)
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
    return (_excel if kind == "xlsx" else _pdf)(server, tabs, notes)


def _excel(server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    book, used = Workbook(), set()
    head, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="533AFD")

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


def _latin(text) -> str:
    return str(text).encode("latin-1", "replace").decode("latin-1")


class _Doc(FPDF):
    title_text = ""

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", size=8)
        self.set_text_color(*MUTE)
        self.cell(0, 6, _latin("%s, page %d of {nb}" % (self.title_text, self.page_no())), align="C")


def _pdf(server: dict, tabs: List[dict], notes: List[dict]) -> bytes:
    pdf = _Doc(orientation="L", format="A4")
    pdf.title_text = "Edge: " + server["host"]
    pdf.set_auto_page_break(True, 16)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.set_text_color(*INK)
    pdf.cell(0, 10, _latin(server["host"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=9)
    pdf.set_text_color(*MUTE)
    pdf.cell(0, 6, _latin("Server details from Edge, made %s" % timefmt.now_local().strftime("%d %b %Y %H:%M ")
                          + timefmt.label()), new_x="LMARGIN", new_y="NEXT")

    def heading(text):
        if pdf.get_y() > 175:
            pdf.add_page()
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(*PURPLE)
        pdf.cell(0, 8, _latin(text), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=9)
        pdf.set_text_color(*INK)
        pdf.set_draw_color(214, 206, 250)

    def grid(rows, widths=None, headings=True):
        with pdf.table(rows=[[_latin(c) for c in r] for r in rows], col_widths=widths, line_height=5.5,
                       first_row_as_headings=headings, text_align="LEFT"):
            pass

    for i, tab in enumerate(tabs):
        pairs = core_rows(server) if i == 0 else []
        if pairs:
            heading("Server")
            grid(pairs, (30, 70), False)
        for group, items in tab["groups"]:
            heading(group)
            grid([(it["field"]["label"], it["text"]) for it in items], (30, 70), False)
        for lst in tab["lists"]:
            heading(lst["field"]["label"])
            if lst["kept"]:
                grid([[c["label"] for c in lst["columns"]]] + [[c["text"] for c in r["cells"]] for r in lst["kept"]])
            else:
                pdf.cell(0, 6, "None", new_x="LMARGIN", new_y="NEXT")
    if notes:
        heading("Notes")
        grid([("When", "Who", "Note")] + [(timefmt.fmt(n["at"]), n["by_name"], n["text"]) for n in notes], (20, 20, 60))
    return bytes(pdf.output())
