"""One server as a PDF report: the Overview on the first page, then every field and list that Edge shows."""
from pathlib import Path
from typing import List, Optional

from fpdf import FPDF
from fpdf.fonts import FontFace
from fpdf.pattern import LinearGradient

from . import overview, shape, timefmt

HERE = Path(__file__).parent
NAVY, BLUE, MUTE, LINE, SOFT = (14, 42, 71), (32, 96, 208), (92, 107, 130), (221, 229, 241), (244, 248, 254)
WHITE, AMBER, INK = (255, 255, 255), (163, 90, 0), (39, 57, 81)
BAND = ["#4A2FB5", "#2457CF", "#1583CF", "#22C3DC"]  # the colours of the logo
TYPES = {"t-java": (83, 58, 253), "t-python": (11, 157, 176), "t-nodejs": (21, 128, 61), "t-nginx": (194, 65, 12),
         "t-geth": (192, 38, 211), "t-other": (124, 135, 159), "t-rest": (196, 203, 220), "t-free": (232, 239, 250)}
LEFT, WIDTH, RIGHT, BOTTOM = 14, 182, 196, 279
MOST_COLUMNS = 8     # a wider list continues in a second table
MOST_TEXT = 300      # a longer value is cut, so that a row always fits on a page


class Report(FPDF):
    def __init__(self, host: str):
        super().__init__(format="A4")
        self.host, self.made = host, "%s %s" % (timefmt.now_local().strftime("%d %b %Y %H:%M"), timefmt.label())
        self.add_font("Inter", "", HERE / "fonts" / "Inter-Regular.ttf")
        self.add_font("Inter", "B", HERE / "fonts" / "Inter-SemiBold.ttf")
        self.add_font("Montserrat", "", HERE / "fonts" / "Montserrat-SemiBold.ttf")
        self.known = {name: set(font.cmap) for name, font in self.fonts.items()}
        self.set_margins(LEFT, 26, LEFT)
        self.set_auto_page_break(True, 297 - BOTTOM)
        self.c_margin = 0
        self.set_title(self.clean("Server report: " + host))
        self.set_creator("Edge")

    # ---- small pieces ----
    def clean(self, value, limit: int = MOST_TEXT) -> str:
        """Text on one line, with a question mark for letters the fonts do not have."""
        value = " ".join(str(value).split())
        value = value if len(value) <= limit else value[:limit - 1] + "\u2026"
        return "".join(c if all(ord(c) in known for known in self.known.values()) else "?" for c in value)

    def ink(self, size: float, colour=INK, bold=False, title=False) -> None:
        self.set_font("Montserrat" if title else "Inter", "B" if bold and not title else "", size)
        self.set_text_color(*colour)

    def put(self, x: float, y: float, value, width: float = 0, align: str = "L") -> float:
        """One line of text, cut to the width. Returns where it ends."""
        value = self.clean(value)
        if width:
            whole = value
            while value and self.get_string_width(value) > width:
                whole = whole[:-1]
                value = whole + "\u2026" if whole else ""
        size = self.get_string_width(value)
        self.set_xy(x + (width - size if align == "R" else (width - size) / 2 if align == "C" else 0), y)
        with self.by_hand():
            self.cell(size, self.font_size * 1.25, value, new_x="RIGHT", new_y="TOP")
        return self.get_x()

    def by_hand(self):
        """Text placed by hand must never start a new page."""
        report = self

        class Off:
            def __enter__(self):
                self.before, report.auto_page_break = report.auto_page_break, False

            def __exit__(self, *args):
                report.auto_page_break = self.before

        return Off()

    def box(self, x, y, w, h, fill=None, line=None, radius: float = 2.5) -> None:
        if fill:
            self.set_fill_color(*fill)
        if line:
            self.set_draw_color(*line)
            self.set_line_width(0.25)
        self.rect(x, y, w, h, style="DF" if fill and line else "F" if fill else "D", round_corners=radius > 0,
                  corner_radius=radius)

    def band(self, x, y, w, h) -> None:
        with self.use_pattern(LinearGradient(self, x, y, x + w, y + h, colors=BAND)):
            self.rect(x, y, w, h, style="F")

    # ---- every page ----
    def header(self):
        if self.page_no() == 1:
            return
        self.band(0, 0, 210, 3)
        self.image(HERE / "static" / "img" / "edge-mark-small.png", LEFT, 7.5, 9)
        self.ink(12, NAVY, title=True)
        self.put(LEFT + 11, 9.2, "edge")
        self.ink(8.5, MUTE)
        self.put(80, 9.8, self.host, RIGHT - 80, "R")
        self.set_draw_color(*LINE)
        self.set_line_width(0.25)
        self.line(LEFT, 19, RIGHT, 19)
        self.set_xy(LEFT, 26)

    def footer(self):
        self.ink(7.5, MUTE)
        self.put(LEFT, 286, "Server & Infrastructure. Made by Edge on %s." % self.made)
        self.set_xy(RIGHT - 40, 286)
        self.cell(40, 4, "Page %d of {nb}" % self.page_no(), align="R")

    # ---- first page ----
    def cover(self, server: dict, read: str) -> None:
        self.band(0, 0, 210, 66)
        with self.rect_clip(0, 0, 210, 66), self.local_context(fill_opacity=0.10):
            self.set_fill_color(*WHITE)
            for x, y, r in ((186, 6, 30), (150, 58, 17), (120, 8, 9), (70, 68, 22)):
                self.circle(x, y, r, style="F")
        self.box(LEFT, 11, 19, 19, WHITE, radius=4)
        self.image(HERE / "static" / "img" / "edge-mark.png", LEFT + 1.8, 12.8, 15.4)
        self.ink(21, WHITE, title=True)
        self.put(LEFT + 23, 11.2, "edge")
        self.ink(6.8, WHITE, title=True)
        self.set_char_spacing(0.7)
        self.put(LEFT + 23.4, 23.5, "SERVER & INFRASTRUCTURE")
        self.set_char_spacing(0)
        self.ink(13, WHITE, title=True)
        self.put(110, 12.5, "Server report", RIGHT - 110, "R")
        self.ink(8.5, WHITE)
        self.put(110, 20, self.made, RIGHT - 110, "R")
        size = 21
        self.ink(size, WHITE, title=True)
        while size > 11 and self.get_string_width(self.clean(server["host"])) > WIDTH:
            size -= 1
            self.ink(size, WHITE, title=True)
        self.put(LEFT, 37, server["host"], WIDTH)
        self.ink(10, WHITE)
        self.put(LEFT, 47.2, "IP address %s%s" % (server["ip"], ", NAT IP " + server["nat_ip"] if server["nat_ip"] else ""), 105)
        self.put(118, 47.2, "Last read " + read if read else "Entered manually", RIGHT - 118, "R")
        x = LEFT
        self.ink(8.5, WHITE, bold=True)
        if server.get("terminated"):
            text = "Terminated"
            width = self.get_string_width(text) + 7
            self.box(x, 55, width, 6.4, (190, 32, 46), radius=3.2)
            self.put(x + 3.5, 56.3, text)
            x += width + 3
        for value in (server["server_type"], server["sub_type"], server["environment"], server["owner_team"]):
            width = min(48, self.get_string_width(self.clean(value)) + 7) if value else 0
            if width and x + width <= RIGHT:
                with self.local_context(fill_opacity=0.2):
                    self.box(x, 55, width, 6.4, WHITE, radius=3.2)
                self.put(x + 3.5, 56.3, value, width - 6.5)
                x += width + 3
        self.set_y(74)

    def panel(self, x, y, w, h, title: str, note: str = "") -> None:
        self.box(x, y, w, h, WHITE, LINE, 3)
        self.ink(10.5, NAVY, title=True)
        end = self.put(x + 5, y + 4.6, title)
        if note:
            self.ink(8, MUTE)
            self.put(end + 2.5, y + 5.4, note, x + w - 5 - end - 2.5)

    def overview(self, ov: dict) -> None:
        top = self.get_y()
        self.tiles(ov, top)
        top += 31
        half = (WIDTH - 4) / 2
        both = bool(ov["cpu"] and ov["disks"])
        height = max(self.cpu_height(ov["cpu"]) if ov["cpu"] else 0, self.disks_height(ov["disks"]) if ov["disks"] else 0)
        if ov["cpu"]:
            self.cpu(ov["cpu"], LEFT, top, half if both else WIDTH, height)
        if ov["disks"]:
            self.disks(ov["disks"], LEFT + (half + 4 if both else 0), top, half if both else WIDTH, height)
        self.services(ov, top + height + 4 if height else top)

    def tiles(self, ov: dict, y: float) -> None:
        tiles = []
        if ov["cpu"]:
            tiles.append(("CPU in use", ov["cpu"]["percent"] + "%", ov["cpu"]["cores"] + " cores" if ov["cpu"]["cores"] else "", ov["cpu"]["hot"]))
        if ov["memory"]:
            m = ov["memory"]
            tiles.append(("Memory in use", "%d%%" % m["percent"], "%s of %s" % (m["used"], m["total"]), m["hot"]))
        if ov["disks"]:
            full = max(ov["disks"], key=lambda d: d["percent"])
            tiles.append(("Fullest disk", full["text"], full["mount"], full["hot"]))
        ports = {p.strip() for s in ov["services"] for p in s["ports"].split(",") if p.strip()}
        tiles.append(("Services", str(len(ov["services"])), "%d port%s" % (len(ports), "" if len(ports) == 1 else "s"), False))
        width = (WIDTH - 4 * (len(tiles) - 1)) / len(tiles)
        for i, (label, value, note, hot) in enumerate(tiles):
            x = LEFT + i * (width + 4)
            self.box(x, y, width, 27, SOFT, LINE, 3)
            self.ink(8.5, MUTE)
            self.put(x + 5, y + 3.8, label, width - 8)
            self.ink(19, AMBER if hot else NAVY, title=True)
            self.put(x + 5, y + 8.8, value)
            self.ink(8, MUTE)
            self.put(x + 5, y + 19.6, note, width - 8)

    def services(self, ov: dict, y: float) -> None:
        """One bar for the whole memory, then one row for each service, down to the end of the page."""
        m, services = ov["memory"], ov["services"]
        self.panel(LEFT, y, WIDTH, BOTTOM - y, "Memory and services" if m else "Services",
                   "%d%%, %s of %s in use" % (m["percent"], m["used"], m["total"]) if m else "")
        x, w, at, line = LEFT + 5, WIDTH - 10, y + 13, 5.9
        if m:
            left, whole = x, sum(p["gb"] for p in m["parts"]) or 1
            for p in m["parts"]:
                size = w * p["gb"] / whole
                self.box(left, at, max(0.3, size - 0.5), 8, TYPES[p["css"]], radius=0)
                left += size
            at += 11
        columns = [(x, 58, "L"), (x + 60, 18, "L"), (x + 79, 32, "L"), (x + 110, 17, "R"), (x + 128, 17, "R"), (x + 146, 26, "R")]
        self.ink(7.8, MUTE)
        for (cx, cw, align), title in zip(columns, ("Service", "Type", "Ports", "Min heap", "Max heap", "Total memory used")):
            self.put(cx, at, title, cw, align)
        at += 5.2
        ends = [("Everything else", "system and services not kept", m["rest"])] if m and m["rest"] else []
        ends += [("Free", "", m["free"])] if m else []
        java = any(s["type"] == "Java" for s in services)
        room = int((BOTTOM - 3 - at - (5 if m and m["java_max"] else 0) - (5 if java else 0)) / line) - len(ends)
        shown = services if len(services) <= room else services[:room - 1]

        def rule():
            self.set_draw_color(*LINE)
            self.set_line_width(0.2)
            self.line(x, at, x + w, at)

        for s in shown:
            rule()
            cells = (s["name"], s["type"], s["ports"] or "no port", s["min"], s["max"], s["text"])
            for n, ((cx, cw, align), value) in enumerate(zip(columns, cells)):
                size = 8.5
                self.ink(size, NAVY if n in (0, 5) else INK, bold=n in (0, 5))
                shift = 3.8 if n == 1 else 0
                while size > 6.5 and self.get_string_width(self.clean(value)) > cw - shift:
                    size -= 0.5
                    self.ink(size, NAVY if n in (0, 5) else INK, bold=n in (0, 5))
                if shift:
                    self.box(cx, at + 1.8, 2.4, 2.4, TYPES[s["css"]], radius=0.6)
                self.put(cx + shift, at + 1.2, value, cw - shift, align)
            at += line
        self.ink(8.5, MUTE)
        if len(shown) < len(services) or not services:
            rule()
            self.put(x, at + 1.2, "and %d more in the Services and ports section" % (len(services) - len(shown)) if services
                     else "No service is kept for this server.", w)
            at += line
        for name, note, value in ends:
            rule()
            self.box(x, at + 1.8, 2.4, 2.4, TYPES["t-free" if name == "Free" else "t-rest"], radius=0.6)
            self.put(x + 3.8, at + 1.2, name, 54)
            self.put(x + 60, at + 1.2, note, 80)
            self.put(x + 146, at + 1.2, value, 26, "R")
            at += line
        if m and m["java_max"]:
            self.ink(7.5, MUTE)
            self.put(x, at + 1.5, "The Java services with a max heap use %s in total now, and their max heaps add up to %s."
                     % (m["java_now"], m["java_max"]), w)
            at += 4.4
        if java:
            self.ink(7.5, MUTE)
            self.put(x, at + 1.5, shape.HEAP_NOTE, w)

    @staticmethod
    def cpu_height(c: dict) -> float:
        return 21 - (-len(c["blocks"]) // 16) * 8 + (2 if c["load"] else -5)

    @staticmethod
    def disks_height(disks: List[dict]) -> float:
        return 15 + 9.6 * min(len(disks), 4)

    def cpu(self, c: dict, x, y, w, height) -> None:
        note = "about %s of %s cores busy" % (c["busy"], c["cores"]) if c["busy"] else c["percent"] + "% in use"
        blocks = c["blocks"]
        self.panel(x, y, w, height, "CPU", note)
        per = min(16, len(blocks))
        gap = 1.2
        size = (w - 10 - gap * (per - 1)) / per
        for i, part in enumerate(blocks):
            bx, by = x + 5 + (i % 16) * (size + gap), y + 13 + (i // 16) * 8
            self.box(bx, by, size, 6.6, TYPES["t-free"], radius=0)
            if part:
                self.box(bx, by, size * part / 100, 6.6, (217, 119, 6) if c["hot"] else BLUE, radius=0)
        if c["load"]:
            self.ink(8, MUTE)
            self.put(x + 5, y + 13 - (-len(blocks) // 16) * 8 + 2, "Load: " + ", ".join("%s (%s)" % (v, k) for k, v in c["load"]), w - 10)

    def disks(self, disks: List[dict], x, y, w, height) -> None:
        shown = sorted(disks, key=lambda d: -d["percent"])[:4] if len(disks) > 4 else disks
        self.panel(x, y, w, height, "Disks", "the 4 fullest of %d" % len(disks) if len(disks) > 4 else "")
        for i, d in enumerate(shown):
            at = y + 13 + i * 9.6
            self.ink(8.5, NAVY, bold=True)
            self.put(x + 5, at, d["mount"], w - 45)
            self.ink(8.5, AMBER if d["hot"] else INK, bold=d["hot"])
            self.put(x + w - 40, at, d["text"] + (" of " + d["size"] if d["size"] else ""), 35, "R")
            self.box(x + 5, at + 4.8, w - 10, 2.2, TYPES["t-free"], radius=1.1)
            if d["percent"]:
                self.box(x + 5, at + 4.8, max(2.3, (w - 10) * d["percent"] / 100), 2.2, (217, 119, 6) if d["hot"] else BLUE, radius=1.1)

    # ---- the pages after it ----
    def need(self, height: float) -> None:
        if self.get_y() + height > BOTTOM:
            self.add_page()

    def section(self, title: str) -> None:
        self.need(42)
        if self.get_y() > 27:
            self.set_y(self.get_y() + 5)
        y = self.get_y()
        self.band(LEFT, y + 0.6, 1.6, 7)
        self.ink(14.5, NAVY, title=True)
        self.put(LEFT + 4.5, y + 0.8, title, WIDTH - 5)
        self.set_xy(LEFT, y + 12)

    def small_title(self, title: str) -> None:
        self.need(30)
        self.ink(10, BLUE, title=True)
        y = self.get_y()
        self.put(LEFT, y, title, WIDTH)
        self.set_xy(LEFT, y + 6.5)

    def pairs(self, items: List[tuple]) -> None:
        """Label above value, three in a row. items: [(label, text, hot)]"""
        width = WIDTH / 3
        for start in range(0, len(items), 3):
            row = items[start:start + 3]
            lines, sizes = [], []
            for _, text, hot in row:
                size = 9.5
                self.ink(size, bold=True)
                # A long host name gets smaller letters before it is broken in two.
                while size > 7 and any(self.get_string_width(word) > width - 9 for word in self.clean(text).split()):
                    size -= 0.5
                    self.ink(size, bold=True)
                sizes.append(size)
                lines.append(self.multi_cell(width - 9, 4.6, self.clean(text) or " ", dry_run=True, output="LINES", align="L"))
            height = 9.4 + 4.6 * max(map(len, lines))
            self.need(height)
            y = self.get_y()
            self.box(LEFT, y, WIDTH, height, SOFT if (start // 3) % 2 == 0 else WHITE, radius=0)
            for i, (label, _, hot) in enumerate(row):
                x = LEFT + i * width + 4
                self.ink(7.8, MUTE)
                self.put(x, y + 2.4, label, width - 8)
                self.ink(sizes[i], AMBER if hot else NAVY, bold=True)
                for n, line in enumerate(lines[i]):
                    self.put(x, y + 6.6 + n * 4.6, line)
            self.set_xy(LEFT, y + height)
        self.set_y(self.get_y() + 5)

    def rows(self, lst: dict) -> None:
        columns, rows = lst["columns"], lst["kept"]
        if not rows or not columns:
            self.ink(9, MUTE)
            self.put(LEFT, self.get_y(), "Nothing recorded.")
            self.set_xy(LEFT, self.get_y() + 9)
            return
        parts = [range(len(columns))]
        if len(columns) > MOST_COLUMNS:  # each further table starts with the first column again
            step = MOST_COLUMNS - 1
            parts = [[0] + list(range(i, min(i + step, len(columns)))) for i in range(1, len(columns), step)]
        for part in parts:
            self.need(24)
            texts = [[self.clean(r["cells"][i]["text"]) for i in part] for r in rows]
            for r, line in zip(rows, texts):
                if r["missing"]:
                    line[0] += " (not found at the last reading)"
            self.ink(8.5)
            widths = [min(60, max(13, *(self.get_string_width(t) + 5 for t in [columns[i]["label"] + " "] + [line[n] for line in texts])))
                      for n, i in enumerate(part)]
            self.set_draw_color(*LINE)
            self.set_line_width(0.2)
            with self.table(col_widths=widths, line_height=4.6, text_align="LEFT", borders_layout="HORIZONTAL_LINES",
                            padding=(1.7, 2, 1.7, 2), cell_fill_color=SOFT, cell_fill_mode="ROWS",
                            headings_style=FontFace(emphasis="BOLD", color=WHITE, fill_color=NAVY)) as table:
                table.row([self.clean(columns[i]["label"]) for i in part])
                for r, line in zip(rows, texts):
                    row = table.row()
                    for n, i in enumerate(part):
                        hot = r["cells"][i]["hot"]
                        row.cell(line[n], style=FontFace(emphasis="BOLD", color=AMBER) if hot else
                                 FontFace(emphasis="BOLD", color=NAVY) if n == 0 else None)
            self.set_y(self.get_y() + 6)

    def remark(self, text: str) -> None:
        self.need(8)
        self.ink(7.8, MUTE)
        self.put(LEFT, self.get_y() - 3, text, WIDTH)
        self.set_xy(LEFT, self.get_y() + 6)

    def note(self, note: dict) -> None:
        self.need(20)
        y = self.get_y()
        self.ink(9.5, NAVY, bold=True)
        self.put(LEFT, y, note["by_name"], 110)
        self.ink(8.5, MUTE)
        self.put(130, y, timefmt.fmt(note["at"]), RIGHT - 130, "R")
        self.set_xy(LEFT, y + 6)
        self.ink(9.5)
        text = "\n".join(self.clean(line, 5000) for line in note["text"].strip().splitlines())
        self.multi_cell(WIDTH, 5, text, align="L", new_x="LMARGIN", new_y="NEXT")
        y = self.get_y() + 3
        self.set_draw_color(*LINE)
        self.line(LEFT, y, RIGHT, y)
        self.set_xy(LEFT, y + 4)


def build(server: dict, core: List[tuple], tabs: List[dict], notes: List[dict]) -> bytes:
    report = Report(server["host"])
    report.add_page()
    report.cover(server, timefmt.fmt(server.get("last_read_at")))
    ov: Optional[dict] = overview.build(tabs)
    if ov:
        report.overview(ov)
        report.add_page()
    for i, tab in enumerate(tabs):
        if i and not tab["groups"] and not tab["lists"]:
            continue
        report.section(tab["name"])
        if i == 0:
            report.small_title("Server")
            report.pairs([(label, text, False) for label, text in core])
        for group, items in tab["groups"]:
            if group != tab["name"]:
                report.small_title(group)
            report.pairs([(it["field"]["label"], it["text"], it["hot"]) for it in items])
        for lst in tab["lists"]:
            if tab["groups"] or len(tab["lists"]) > 1 or lst["field"]["label"] != tab["name"]:
                report.small_title(lst["field"]["label"])
            report.rows(lst)
            if shape.is_services(lst["field"]) and lst["kept"]:
                report.remark(shape.HEAP_NOTE)
    if notes:
        report.section("Notes")
        for n in notes:
            report.note(n)
    return bytes(report.output())
