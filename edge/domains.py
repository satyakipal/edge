"""Domain Hub: the domains of every environment, how they are routed, and when their certificates expire.

The expiry date comes from the domain itself. When Edge cannot reach a domain, a person types the date.
"""
import ipaddress
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import certificates, timefmt
from .db import oid, utcnow

log = logging.getLogger(__name__)
CHECK_EVERY = timedelta(hours=24)
LOOK_EVERY = 300        # seconds between looks for domains that are due
AT_ONCE = 16
RED, AMBER = 30, 60     # days left
ROWS = 50
LONGEST, TODAY_AT = 400, 12  # the overview's calendar: its days, and where today is in percent
DIRECTIONS = ("Inbound", "Outbound")
TEXTS = {"note": ("Note", 200), "lb_vip": ("LB VIP", 100), "lb_nat_ip": ("LB NAT IP", 200)}
PORTS = {"lb_ports": "LB ports", "ports": "Ports"}
_LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)")


class DomainError(ValueError):
    pass


# ---- what a person types ----
def _text(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def parse_name(text: str) -> tuple:
    """https://api.example.com:8443/ becomes ("api.example.com", 8443)."""
    text = "".join((text or "").split())
    wrong = DomainError("Enter a domain name, such as https://api.example.com")
    try:
        parts = urlsplit(text if "://" in text else "https://" + text)
        name, port = (parts.hostname or "").rstrip("."), parts.port or 443
        name.encode("ascii")
    except UnicodeEncodeError:
        try:
            name = name.encode("idna").decode("ascii")
        except UnicodeError:
            raise wrong
    except ValueError:
        raise wrong
    if parts.scheme not in ("http", "https") or parts.username or not name or len(name) > 253:
        raise wrong
    if not all(_LABEL.fullmatch(p) for p in name.split(".")):
        raise wrong
    return name, port


def _ip(text: str, where: str) -> str:
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise DomainError("%s: %s is not an IP address." % (where, text))


def _ports(text: str, where: str) -> str:
    found = [p for p in re.split(r"[,;\s]+", text or "") if p]
    for p in found:
        ends = p.split("-")
        if len(ends) > 2 or not all(re.fullmatch(r"[0-9]{1,5}", e) and 0 < int(e) < 65536 for e in ends):
            raise DomainError("%s: %s is not a port." % (where, p[:20]))
    return ", ".join(found)[:200]


def _rows(form, prefix: str, keys: tuple) -> List[tuple]:
    """Rows typed as prefix.N.key, in the order of N, without empty ones."""
    numbers = sorted({int(m.group(1)) for m in (re.fullmatch(prefix + r"\.([0-9]{1,6})\.\w+", k) for k in form) if m})
    rows = [tuple(_text(form.get("%s.%d.%s" % (prefix, n, k))) for k in keys) for n in numbers]
    return [r for r in rows if r[0] or r[1]][:ROWS]


def from_form(form, environments: List[str]) -> dict:
    name, port = parse_name(form.get("name"))
    out = {"name": name, "port": port, "environment": form.get("environment", ""), "check": form.get("check") != "0"}
    if out["environment"] not in environments:
        raise DomainError("Choose an environment.")
    out.update({key: _text(form.get(key), limit) for key, (_, limit) in TEXTS.items()})
    out.update({key: _ports(form.get(key), label) for key, label in PORTS.items()})
    out["public_ips"] = []
    for ip, direction in _rows(form, "public", ("ip", "direction")):
        if ip:
            out["public_ips"].append({"ip": _ip(ip, "Public IP"), "direction": direction if direction in DIRECTIONS else ""})
    out["servers"] = [{"host": host, "ip": _ip(ip, "Backend server IP") if ip else ""}
                      for host, ip in _rows(form, "server", ("host", "ip"))]
    typed = (form.get("typed") or "").strip()
    try:
        out["typed"] = date.fromisoformat(typed).isoformat() if typed else ""
    except ValueError:
        raise DomainError("Enter the expiry date as day, month and year.")
    if not out["check"] and not out["typed"]:
        raise DomainError("Type the expiry date, or let Edge read it from the domain.")
    return out


# ---- what is shown ----
def address(doc: dict) -> str:
    return doc["name"] if doc["port"] == 443 else "%s:%d" % (doc["name"], doc["port"])


def expiry(doc: dict) -> dict:
    """{"on", "days", "gone", "state", "text", "how"}. A date read from the domain wins until Edge cannot reach it any more."""
    cert, now = doc.get("cert"), timefmt.now_local()
    typed = doc.get("typed") if not doc["check"] or doc.get("error") else ""
    if typed:
        on, how = date.fromisoformat(typed), "typed"
        gone = on < now.date()
    elif cert and doc["check"]:
        moment = timefmt.to_local(cert["expires"])
        on, gone = moment.date(), moment <= now
        how = "last read %s" % timefmt.fmt(cert["read_at"], "%d %b %Y", False) if doc.get("error") else "read from domain"
    else:
        return {"on": None, "days": None, "gone": False, "state": "none", "text": "No date", "how": "Edge can't reach it" if doc.get("error") else "not checked yet"}
    days = (on - now.date()).days
    many = lambda n: "%d day%s" % (n, "" if n == 1 else "s")
    if gone:
        text = "Expired %s ago" % many(-days) if days else "Expired today"
    else:
        text = "%s left" % many(days) if days else "Expires today"
    state = "bad" if gone or days <= RED else "soon" if days <= AMBER else "ok"
    return {"on": on, "days": days, "gone": gone, "state": state, "text": text, "how": how}


def issuer(doc: dict) -> str:
    return doc["cert"]["issuer"] if doc.get("cert") and expiry(doc)["how"] != "typed" else ""


def _months(first: date, days: int) -> List[date]:
    """The first day of each month within `days` of `first`."""
    out, day = [], first.replace(day=1)
    while True:
        day = (day + timedelta(days=32)).replace(day=1)
        if (day - first).days > days:
            return out
        out.append(day)


def timeline(rows: List[dict], environments: List[str]) -> dict:
    """The overview's calendar, in percent of its width: a bar for each domain from today to the expiry date.

    Expired ones sit left of today. The calendar covers up to 13 months, and later dates run off its end.
    """
    left = [r["expiry"]["days"] for r in rows if r["expiry"]["days"] is not None]
    today, span = timefmt.now_local().date(), min(LONGEST, max([90] + left) + 5)
    place = lambda days: round(TODAY_AT + (100 - TODAY_AT) * days / span, 2)
    months = []
    for day in _months(today, span):
        x = place((day - today).days)
        if TODAY_AT + 5 < x < 97:  # clear of the word Today and of the edge
            months.append({"x": x, "text": day.strftime("%b %Y" if day.month == 1 or not months else "%b")})

    def bar(e: dict) -> dict:
        if e["days"] is None:
            return {"kind": "none"}
        if e["gone"]:
            return {"kind": "gone", "x": round(max(1.5, TODAY_AT - 2.5 + e["days"] * TODAY_AT / 90), 2)}
        kind = "beyond" if e["days"] > span else "left"
        return {"kind": kind, "width": round(max(0.8, place(min(e["days"], span)) - TODAY_AT), 2)}

    groups = [{"name": env, "rows": [dict(r, bar=bar(r["expiry"])) for r in rows if r["environment"] == env]} for env in environments]
    return {"today": TODAY_AT, "months": months, "groups": [g for g in groups if g["rows"]]}


class Domains:
    def __init__(self, db):
        self.db, self.col = db, db.domains

    def get(self, domain_id) -> Optional[dict]:
        doc = self.col.find_one({"_id": oid(domain_id)})
        return self._shown(doc) if doc else None

    @staticmethod
    def _shown(doc: dict) -> dict:
        return dict(doc, address=address(doc), expiry=expiry(doc), issuer=issuer(doc))

    def find(self, terms: List[str] = (), environment: str = "") -> List[dict]:
        """Domains that hold every word, the soonest expiry first and those without a date last."""
        query: Dict[str, object] = {"environment": environment} if environment else {}
        if terms:
            query["$and"] = [{"search": {"$regex": re.escape(t)}} for t in terms]
        rows = [self._shown(d) for d in self.col.find(query)]
        return sorted(rows, key=lambda r: (r["expiry"]["days"] is None, r["expiry"]["days"] or 0, r["name"], r["port"]))

    @staticmethod
    def search_text(doc: dict) -> str:
        words = [address(doc), doc["environment"], doc["note"], doc["lb_vip"], doc["lb_nat_ip"], doc["lb_ports"], doc["ports"]]
        words += [p["ip"] for p in doc["public_ips"]] + [w for s in doc["servers"] for w in (s["host"], s["ip"])]
        return " ".join(filter(None, words)).lower()

    def _taken(self, name: str) -> DomainError:
        """A domain name is kept once, whatever its port or environment."""
        other = self.col.find_one({"name": name}) or {}
        return DomainError("%s is already in Edge, under %s. Change that one instead." % (name, other.get("environment", "another environment")))

    def create(self, values: dict, user: str) -> dict:
        now = utcnow()
        doc = dict(values, cert=None, error="", checked_at=None, next_check=now, version=1, created_at=now, created_by=user,
                   updated_at=now, updated_by=user)
        doc["search"] = self.search_text(doc)
        try:
            doc["_id"] = self.col.insert_one(doc).inserted_id
        except DuplicateKeyError:
            raise self._taken(doc["name"])
        return doc

    def update(self, doc: dict, values: dict, version, user: str) -> dict:
        change = dict(values, updated_at=utcnow(), updated_by=user, search=self.search_text(values))
        if (doc["name"], doc["port"]) != (values["name"], values["port"]):
            change.update(cert=None, error="", checked_at=None)  # they belong to the old name
        try:
            saved = self.col.find_one_and_update({"_id": doc["_id"], "version": version}, {"$set": change, "$inc": {"version": 1}},
                                                 return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            raise self._taken(values["name"])
        if saved is None:
            raise DomainError("Someone else changed this domain in the meantime. Open it again and repeat your change.")
        return saved

    def remove(self, doc: dict) -> None:
        self.col.delete_one({"_id": doc["_id"]})

    # ---- certificates ----
    def check(self, doc: dict, ca_file: str = "") -> str:
        """Reads the certificate now. Returns what went wrong, or ''."""
        now = utcnow()
        change = {"checked_at": now, "next_check": now + CHECK_EVERY, "error": ""}
        try:
            # A typed date was only a stand-in, so it goes once the domain can be read.
            change.update(cert=dict(certificates.read(doc["name"], doc["port"], ca_file), read_at=now), typed="")
        except certificates.CertificateError as exc:
            change["error"] = str(exc)
        # Not saved when someone renamed the domain or stopped the checks in the meantime.
        self.col.update_one({"_id": doc["_id"], "name": doc["name"], "port": doc["port"], "check": True}, {"$set": change})
        return change["error"]

    def check_all(self, docs: List[dict], ca_file: str = "") -> List[str]:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            return list(pool.map(lambda d: self.check(d, ca_file), [d for d in docs if d["check"]]))

    def check_due(self, ca_file: str = "") -> int:
        """Checks every domain whose day is over. Taking one moves its time on, so no other process takes it too."""
        done = 0
        while True:
            now = utcnow()
            doc = self.col.find_one_and_update({"check": True, "next_check": {"$lte": now}},
                                               {"$set": {"next_check": now + CHECK_EVERY}})
            if doc is None:
                return done
            self.check(doc, ca_file)
            done += 1


def start_checks(app) -> None:
    """Keeps the certificates fresh while Edge runs. Every Gunicorn worker may call this."""
    domains, ca_file = Domains(app.extensions["mongo_db"]), app.config["EDGE"]["agent"].get("ca_file") or ""

    def run():
        wait = threading.Event()
        while True:
            try:
                domains.check_due(ca_file)
            except Exception:
                log.exception("The daily certificate check stopped; it starts again in %d seconds", LOOK_EVERY)
            wait.wait(LOOK_EVERY)

    threading.Thread(target=run, name="certificate-checks", daemon=True).start()
