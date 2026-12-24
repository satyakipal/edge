import io
import socket
import ssl
import threading
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from openpyxl import load_workbook

from edge import domains, timefmt
from edge.domains import DomainError, Domains, expiry, parse_name

from .conftest import fields_of


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def site(tmp_path):
    """A pretend https site on localhost. site.show(days) changes when its certificate expires."""
    class Site:
        def show(self, days, name="localhost"):
            key, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
            issuer = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Sample Trust"), x509.NameAttribute(NameOID.COMMON_NAME, "Sample CA 1")])
            cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])).issuer_name(issuer)
                    .public_key(key.public_key()).serial_number(0xABC).not_valid_before(now - timedelta(days=400))
                    .not_valid_after(now + timedelta(days=days, minutes=5))
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(name), x509.DNSName("www.example.com")]), False).sign(key, hashes.SHA256()))
            path = tmp_path / "site.pem"
            path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                             + cert.public_bytes(serialization.Encoding.PEM))
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(path)

    site, listener = Site(), socket.create_server(("127.0.0.1", 0))
    site.port = listener.getsockname()[1]
    site.show(100)

    def serve():
        while True:
            try:
                raw = listener.accept()[0]
            except OSError:
                return
            try:
                raw.settimeout(5)
                with site.context.wrap_socket(raw, server_side=True) as s:
                    s.recv(1)
            except OSError:
                raw.close()

    threading.Thread(target=serve, daemon=True).start()
    yield site
    listener.close()


def add(browser, name="https://localhost:1", environment="Production", **extra):
    fields = {"name": name, "environment": environment, "check": "1", "note": "Open to public", "lb_vip": "No", "lb_nat_ip": "10.30.5.10",
              "lb_ports": "443", "ports": "9443", "public.0.ip": "203.0.113.10", "public.0.direction": "Inbound", "public.4.ip": "203.0.113.44",
              "public.4.direction": "Outbound", "server.0.host": "app-gw-01", "server.0.ip": "10.40.1.11", "server.1.host": "app-gw-02",
              "server.1.ip": "10.40.1.12"}
    fields.update(extra)
    return browser.send("/domains/add", fields).get_data(as_text=True)


def test_names():
    assert parse_name("https:// api.example.com/") == ("api.example.com", 443)
    assert parse_name("API.example.com:8443/x?y") == ("api.example.com", 8443)
    assert parse_name("bücher.example")[0] == "xn--bcher-kva.example"
    for wrong in ("", "https://", "a b@c", "ftp://x.com", "x..com", "-x.com", "x.com:99999", "<b>", "user:pw@x.com", "a" * 64 + ".com"):
        with pytest.raises(DomainError):
            parse_name(wrong)


def test_days_left():
    today = timefmt.now_local().date()
    doc = lambda n, **more: dict({"check": False, "typed": (today + timedelta(days=n)).isoformat(), "cert": None, "error": ""}, **more)
    for n, state, text in ((-2, "bad", "Expired 2 days ago"), (-1, "bad", "Expired 1 day ago"), (0, "bad", "Expires today"), (1, "bad", "1 day left"),
                           (30, "bad", "30 days left"), (31, "soon", "31 days left"), (60, "soon", "60 days left"), (61, "ok", "61 days left")):
        e = expiry(doc(n))
        assert (e["state"], e["text"], e["how"]) == (state, text, "typed"), n
    assert expiry(doc(5, check=True, typed=""))["how"] == "not checked yet"


def test_timeline():
    row = lambda env, days, gone=False: {"environment": env, "expiry": {"days": days, "gone": gone}}
    line = domains.timeline([row("UAT", -900, True), row("UAT", 0), row("UAT", 60), row("UAT", 4000), row("Production", None)], ["Production", "UAT", "Test"])
    assert [g["name"] for g in line["groups"]] == ["Production", "UAT"] and line["groups"][0]["rows"][0]["bar"] == {"kind": "none"}
    gone, zero, sixty, far = [r["bar"] for r in line["groups"][1]["rows"]]
    assert gone["kind"] == "gone" and 0 < gone["x"] < line["today"] and 0 < zero["width"] < sixty["width"] < far["width"] <= 100 - line["today"]
    assert far["kind"] == "beyond" and 11 <= len(line["months"]) <= 13 and all(line["today"] < m["x"] < 97 for m in line["months"])


def test_certificate_is_read(admin, editor, viewer, db, site):
    page = add(admin, "https://localhost:%d" % site.port)
    assert "100 days left" in page and "Sample Trust" in page and "Sample CA 1" in page and "www.example.com" in page and "ABC" in page
    assert "Browsers may warn" in page and "203.0.113.44 (Outbound)" in page and "app-gw-02" in page
    doc = db.domains.find_one()
    url = "/domains/%s" % doc["_id"]

    site.show(-3)  # an expired certificate is read as well
    assert "Expired 3 days ago" in editor.post(url + "/check").get_data(as_text=True) or "Expired 2 days ago" in editor.get(url)
    assert "1 expired" in viewer.get("/domains")
    site.show(45)
    assert "1 certificate read." in editor.post("/domains/check").get_data(as_text=True)
    assert "45 days left" in viewer.get("/domains") and "read from domain" in viewer.get("/domains")
    assert viewer.post(url + "/check").status_code == 403 and viewer.post("/domains/check").status_code == 403


def test_typed_date_until_the_domain_answers(admin, editor, db, site):
    page = add(admin, "localhost:%d" % closed_port())
    assert "could not connect" in page and "No date" in page
    doc = db.domains.find_one()
    url = "/domains/%s" % doc["_id"]
    fields = dict(fields_of(editor.get(url + "/edit"), "domain-form"))
    fields["typed"] = (timefmt.now_local().date() + timedelta(days=20)).isoformat()
    page = editor.send(url + "/edit", fields).get_data(as_text=True)
    assert "20 days left" in page and "A person typed this date" in page and "typed" in editor.get("/domains")
    assert "someone else" in editor.send(url + "/edit", fields).get_data(as_text=True).lower()  # an old version

    db.domains.update_one({}, {"$set": {"port": site.port}})
    page = editor.post(url + "/check").get_data(as_text=True)
    assert "100 days left" in page and db.domains.find_one()["typed"] == ""
    db.domains.update_one({}, {"$set": {"port": closed_port()}})  # away again: the last reading stays
    page = editor.post(url + "/check").get_data(as_text=True)
    assert "100 days left" in page and "last read" in editor.get("/domains/environment?env=Production").lower()


def test_always_typed(admin, db, site):
    where = "https://localhost:%d" % site.port
    assert "Type the expiry date, or let" in add(admin, where, check="0") and not db.domains.count_documents({})
    page = add(admin, where, check="0", typed="2040-01-31")
    assert "31 Jan 2040" in page and "Sample Trust" not in page and "Check certificate now" not in page
    assert Domains(db).check_due() == 0


def test_form_keeps_what_was_typed(admin, db):
    for field, value, message in (("public.0.ip", "300.1.1.1", "is not an IP address"), ("server.1.ip", "x", "is not an IP address"),
                                  ("ports", "99999", "is not a port"), ("environment", "Mars", "Choose an environment"), ("typed", "soon", "Enter the expiry date")):
        page = add(admin, **{field: value})
        assert message in page and "app-gw-02" in page and "203.0.113.44" in page, field
    assert not db.domains.count_documents({})
    add(admin)
    add(admin)
    for same in ("http://LOCALHOST/", "localhost:8443", "localhost."):  # one domain name, once, in any environment
        assert "localhost is already in Edge, under Production" in add(admin, same, "UAT"), same
    add(admin, "https://127.0.0.1:1")
    other = db.domains.find_one({"name": "127.0.0.1"})
    url = "/domains/%s/edit" % other["_id"]
    fields = dict(fields_of(admin.get(url), "domain-form"), name="https://localhost")
    assert "already in Edge" in admin.send(url, fields).get_data(as_text=True) and db.domains.count_documents({}) == 2


def test_roles_and_pages(admin, editor, viewer, db):
    assert "No domains yet" in viewer.get("/domains")
    add(editor)
    add(admin, "https://127.0.0.1:2", "UAT", note="<b>Office</b>")
    url = "/domains/%s" % db.domains.find_one({"environment": "UAT"})["_id"]
    for browser in (editor, viewer):
        assert browser.post(url + "/delete").status_code == 403
    viewer.get("/domains/add", 403)
    assert "Add domain" in editor.get("/domains") and "Add domain" not in viewer.get("/domains")
    viewer.get(url + "/edit", 403)
    page = viewer.get("/domains")
    assert page.index("Open Production") < page.index("Open UAT") and "Open Development" not in page
    assert "2 without certificate data" in page and "Type the date" not in page and "Type the date" in editor.get("/domains")
    assert "&lt;b&gt;Office" in page and "<b>Office" not in page
    page = viewer.get("/domains/environment?env=UAT")
    assert "Copy UAT table" in page and "127.0.0.1:2" in page and "localhost:1<" not in page
    viewer.get("/domains/environment?env=Nowhere", 404)
    viewer.get("/domains/nonsense", 404)
    assert "No domains match" in viewer.get("/domains?q=zzz") and "127.0.0.1:2" in viewer.get("/domains?q=app-gw uat")
    assert "<h2>Domains" in viewer.get("/search?q=203.0.113.44")
    assert "deleted" in admin.post(url + "/delete").get_data(as_text=True) and db.domains.count_documents({}) == 1


def test_export(admin, viewer):
    add(admin, note="=cmd()")
    add(admin, "https://127.0.0.1:2", "UAT")
    res = viewer.http.get("/domains/export.xlsx?env=Production")
    rows = [[c.value for c in r] for r in load_workbook(io.BytesIO(res.data))["Domains"]]
    assert len(rows) == 2 and rows[1][:3] == ["localhost:1", "=cmd()", "Production"]
    assert rows[1][7:14] == ["203.0.113.10 (Inbound), 203.0.113.44 (Outbound)", "No", "10.30.5.10", "443", "app-gw-01, app-gw-02", "10.40.1.11, 10.40.1.12", "9443"]


def test_environment_rename_and_remove(admin, viewer, db):
    add(admin, environment="UAT")
    env = db.lists.find_one({"name": "Environment"})
    url = "/admin/lists/%s" % env["_id"]
    assert "renamed but not removed" in admin.post(url, do="remove", value="UAT").get_data(as_text=True)
    admin.post(url, do="rename", value="UAT", new="Staging")
    assert db.domains.find_one()["environment"] == "Staging" and "localhost:1" in viewer.get("/domains?q=staging")


def test_daily_check_takes_each_domain_once(admin, db, site):
    add(admin, "https://localhost:%d" % site.port)
    store = Domains(db)
    assert store.check_due() == 0  # checked when it was added
    db.domains.update_one({}, {"$set": {"next_check": datetime.now(timezone.utc) - timedelta(minutes=1), "cert": None}})
    done = []
    workers = [threading.Thread(target=lambda: done.append(store.check_due())) for _ in range(4)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert sum(done) == 1 and db.domains.find_one()["cert"]["issuer"] == "Sample Trust"
    assert db.domains.find_one()["next_check"] > datetime.now(timezone.utc) + domains.CHECK_EVERY - timedelta(minutes=5)
