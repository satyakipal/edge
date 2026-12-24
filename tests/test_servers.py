import io
import re

from openpyxl import load_workbook

from edge import shape

from .conftest import fields_of, service, start


def fid(db, *path):
    return shape.field_id(list(path))


def change(fields, name, value):
    assert name in dict(fields), name
    return [(k, value if k == name else v) for k, v in fields]


def row_key(db, server, path, name):
    template = db.templates.find_one({"_id": server["template_id"]})
    import json
    field = next(f for f in template["fields"] if f["path"] == [path])
    col = next(c["id"] for c in field["columns"] if c["key"] == "name")
    return next(r["key"] for r in shape.list_rows(field, json.loads(server["reading"])) if r["cells"][col] == name)


def test_add_through_url_shows_in_the_list(admin, added, host):
    page = admin.get("/")
    for text in ("app-01", "10.0.0.1", "Application, Tomcat", "Production", "12.5%", "tomcat-orders 8080"):
        assert text in page, text
    assert host.seen[0]["Authorization"] == "Bearer sesame"


def test_only_ticked_rows_are_kept_and_stay_kept(admin, viewer, db, host):
    page = start(admin, db, host.url)
    fields = fields_of(page.get_data(as_text=True))
    services = fid(db, "services")
    sample_app = next(v for k, v in fields if k == "k." + services)  # first row
    fields = [(k, v) for k, v in fields if (k, v) != ("k." + services, sample_app)]
    admin.send(page.request.path, fields)
    server = db.servers.find_one()
    view = viewer.get("/servers/%s" % server["_id"])
    assert "tomcat-orders" in view and "sample-app" not in view

    host.data["services"].append(service("newcomer", "Python", "99"))
    assert "New reading received" in admin.post("/servers/%s/read" % server["_id"]).get_data(as_text=True)
    view = viewer.get("/servers/%s" % server["_id"])
    assert "newcomer" in view and "sample-app" not in view  # new ones are kept by default, unticked ones stay out
    host.data["services"] = host.data["services"][1:]
    admin.post("/servers/%s/read" % server["_id"])
    host.data["services"].append(service("sample-app", "Java"))  # it stopped for a while
    admin.post("/servers/%s/read" % server["_id"])
    assert "sample-app" not in viewer.get("/servers/%s" % server["_id"])
    assert "sample-app" in admin.get("/servers/%s/edit" % server["_id"])  # a Super Admin can tick it


def test_all_services(admin, editor, viewer, db, added, host):
    url = "/servers/%s" % added["_id"]
    host.data["other_services"] += [service("mongod", "Other", "27017"), service("crond", "Other")]
    editor.post(url + "/read")
    page = admin.get(url)
    assert "All services (5)" in page and "crond" in page
    for who in (editor, viewer):
        text = who.get(url) + who.get("/")
        assert "All services" not in text and "mongod" not in text and "crond" not in text
        assert who.post(url + "/services", s="x", version="1").status_code == 403
    assert "crond" not in editor.get(url + "/edit")

    def ticks():
        page = admin.get(url)
        names = dict(re.findall(r'name="s" value="(\w+)" aria-label="Show (.+?) in Services', page))
        version = re.search(r'name="version" value="(\d+)"', page).group(1)
        return {n: k for k, n in names.items()}, version

    keys, version = ticks()
    fields = [("version", version)] + [("s", keys[n]) for n in ("tomcat-orders", "mongod")]
    assert "Services and ports updated" in admin.send(url + "/services", fields).get_data(as_text=True)
    assert "Someone else changed" in admin.send(url + "/services", fields[:2]).get_data(as_text=True)
    assert "mongod 27017" in viewer.get("/?q=mongod") and "sample-app" not in viewer.get(url)

    # It stays through new readings, also while it is stopped, and people can edit it like the others
    services, mongod = fid(db, "services"), keys["mongod"]
    port = "r.%s.%s.%s" % (services, mongod, shape.column_id("ports"))
    editor.send(url + "/edit", change(fields_of(editor.get(url + "/edit")), port, "27099"))
    editor.post(url + "/read")
    assert "27099" in viewer.get(url) and "sample-app" not in viewer.get(url)
    host.data["other_services"].pop(1)
    editor.post(url + "/read")
    assert "mongod" in viewer.get(url) and "Not found at the last reading" in viewer.get(url)
    book = load_workbook(io.BytesIO(viewer.http.get(url + "/download?format=xlsx").data))
    text = str([[c.value for c in row] for ws in book for row in ws])
    assert "mongod" in text and "crond" not in text

    # A Super Admin can take it out again, in either tab
    fields = [(k, v) for k, v in fields_of(admin.get(url + "/edit")) if (k, v) != ("k." + services, mongod)]
    admin.send(url + "/edit", fields)
    assert "mongod" not in viewer.get(url)


def test_all_services_of_an_older_host_script(admin, added, host):
    del host.data["other_services"]
    admin.post("/servers/%s/read" % added["_id"])
    page = admin.get("/servers/%s" % added["_id"])
    assert "All services (2)" in page and "older host script" in page


def test_kept_service_that_stopped_is_still_shown(admin, added, host):
    host.data["services"] = host.data["services"][:1]
    admin.post("/servers/%s/read" % added["_id"])
    host.data["cpu"]["used_percent"] = 91.0
    admin.post("/servers/%s/read" % added["_id"])
    view = admin.get("/servers/%s" % added["_id"])
    assert "tomcat-orders" in view and "Not found at the last reading" in view
    assert "91%" in admin.get("/")


def test_edited_value_survives_a_new_reading(editor, db, added, host):
    url = "/servers/%s" % added["_id"]
    cpu = "f." + fid(db, "cpu", "used_percent")
    editor.send(url + "/edit", change(fields_of(editor.get(url + "/edit")), cpu, "60"))
    host.data["cpu"]["used_percent"] = 44.0
    editor.post(url + "/read")
    view = editor.get(url)
    assert "60%" in view and "edited, host says 44%" in view
    # Typing the host's own value again ends the edit.
    editor.send(url + "/edit", change(fields_of(editor.get(url + "/edit")), cpu, "44"))
    assert db.servers.find_one()["edits"] == {}


def test_editor_cannot_drop_rows_or_change_host(editor, db, added):
    url = "/servers/%s/edit" % added["_id"]
    page = editor.get(url)
    services = fid(db, "services")
    assert "k." + services not in page
    fields = fields_of(page) + [("kp." + services, "1"), ("host", "hacked"), ("ip", "1.1.1.1")]
    editor.send(url, fields)
    after = db.servers.find_one()
    assert after["keep"] == added["keep"] and after["host"] == "app-01" and after["ip"] == "10.0.0.1"


def test_editor_can_edit_a_row(editor, db, added):
    url = "/servers/%s" % added["_id"]
    key = row_key(db, added, "services", "tomcat-orders")
    name = "r.%s.%s.%s" % (fid(db, "services"), key, shape.column_id("user"))
    editor.send(url + "/edit", change(fields_of(editor.get(url + "/edit")), name, "svc-orders"))
    view = editor.get(url)
    assert "svc-orders" in view and "edited, host says x" in view


def test_two_people_editing_at_once(editor, admin, db, added):
    url = "/servers/%s/edit" % added["_id"]
    old = fields_of(editor.get(url))
    admin.send(url, change(fields_of(admin.get(url)), "nat_ip", "203.0.113.9"))
    assert "Someone else changed this server" in editor.send(url, change(old, "nat_ip", "203.0.113.1")).get_data(as_text=True)
    assert db.servers.find_one()["nat_ip"] == "203.0.113.9"


def test_address_that_now_answers_as_another_host(admin, db, added, host):
    host.data["host"].update(hostname="other", ip="10.0.0.2")
    page = admin.post("/servers/%s/read" % added["_id"]).get_data(as_text=True)
    assert "now answers as other" in page
    assert db.servers.find_one()["host"] == "app-01"


def test_same_ip_twice(admin, db, added, host):
    page = start(admin, db, host.url)
    done = admin.send(page.request.path, fields_of(page.get_data(as_text=True)))
    assert "already in Edge" in done.get_data(as_text=True) and db.servers.count_documents({}) == 1


def test_manual_server_with_rows(admin, editor, db):
    page = start(admin, db, "", how="manual")
    fields = fields_of(page.get_data(as_text=True))
    services = fid(db, "services")
    name = "r.%s.0.%s" % (services, shape.column_id("name"))
    fields = [f for f in fields if f[0] not in ("host", "ip")]
    fields += [("host", "db-01"), ("ip", "10.0.0.7"), ("mr." + services, "0"), (name, "oracle")]
    assert "db-01 saved" in admin.send(page.request.path, fields).get_data(as_text=True)
    server = db.servers.find_one()
    url = "/servers/%s" % server["_id"]
    assert "oracle" in admin.get(url) and "Read host now" not in admin.get(url)
    # An editor changes the row but cannot remove it.
    fields = [f for f in fields_of(editor.get(url + "/edit")) if f[0] != "mr." + services]
    editor.send(url + "/edit", change(fields, name, "oracle-listener"))
    assert "oracle-listener" in editor.get(url)


def test_bad_addresses(admin, db, host):
    def error(url):
        return start(admin, db, url).get_data(as_text=True)

    assert "full address" in error("app-01:9105") and "full address" in error("file:///etc/passwd")
    assert "not a server Edge can read" in error("http://169.254.169.254/latest")
    assert "Leave user names" in error("http://a:b@127.0.0.1/")
    assert "could not reach" in error("http://127.0.0.1:1/edge")
    host.data = b"<html>"
    assert "did not answer with JSON" in error(host.url)
    host.status = 403
    assert "refused the request" in error(host.url)
    host.status = 302
    assert "error 302" in error(host.url)
    host.status, host.data = 200, {"a": 1}
    start(admin, db, host.url.replace("/edge", "/other"))
    assert "Authorization" not in host.seen[-1]  # the secret only goes to host scripts


def test_search_filters_and_odd_text(admin, db, added):
    assert "app-01" in admin.get("/?q=tomcat-orders") and "No servers match" in admin.get("/?q=(((")
    assert "No servers match" in admin.get("/?env=UAT") and "app-01" in admin.get("/?type=Application&page=99")


def test_notes(admin, editor, viewer, added):
    url = "/servers/%s" % added["_id"]
    editor.post(url + "/notes", note="<b>Patching</b> on Sunday")
    page = viewer.get(url)
    assert "&lt;b&gt;Patching" in page and "Add note" not in page and "Notes (1)" in page
    assert viewer.post(url + "/notes", note="x").status_code == 403


def test_downloads(viewer, db, added, editor, host):
    url = "/servers/%s" % added["_id"]
    editor.post(url + "/notes", note="=HYPERLINK(1) \u2603")
    pdf = viewer.http.get(url + "/download?format=pdf&notes=1")
    assert pdf.data.startswith(b"%PDF") and "edge-app-01.pdf" in pdf.headers["Content-Disposition"]
    book = load_workbook(io.BytesIO(viewer.http.get(url + "/download?format=xlsx&notes=1").data))
    assert book.sheetnames[0] == "General info" and book["Notes"]["C2"].data_type == "s"
    assert [c.value for c in book["Services and ports"][3]][:3] == ["tomcat-orders", "Java", "8080"]
    assert "Notes" not in load_workbook(io.BytesIO(viewer.http.get(url + "/download?format=xlsx").data)).sheetnames


def test_pdf_with_odd_data(viewer, admin, db, added, editor, host):
    url = "/servers/%s" % added["_id"]
    host.data["host"]["os"] = "x" * 900
    host.data["services"] += [service("name-%d \u0623\u062d" % i * 9, "Java", "80%02d" % i, used=i) for i in range(60)]
    host.data["memory"]["used_gb"] = 0
    editor.post(url + "/read")
    editor.post(url + "/notes", note="line\n" * 700)
    assert viewer.http.get(url + "/download?format=pdf&notes=1").data.startswith(b"%PDF")
    manual = {"host": "typed", "ip": "10.0.0.9"}
    page = start(admin, db, "", how="manual")
    admin.send(page.request.path, [(k, manual.get(k, v)) for k, v in fields_of(page.get_data(as_text=True))])
    typed = db.servers.find_one({"host": "typed"})
    assert viewer.http.get("/servers/%s/download?format=pdf" % typed["_id"]).data.startswith(b"%PDF")


def test_email(viewer, added, monkeypatch, app):
    url, sent = "/servers/%s/email" % added["_id"], []
    assert "not set up" in viewer.post(url, to="a@example.com").get_data(as_text=True)
    app.config["EDGE"]["mail"].update(host="mail", from_address="edge@example.com", allowed_domains=["example.com"])
    from edge import mailer

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def has_extn(self, name): return False
        def send_message(self, msg, to_addrs): sent.append((msg, to_addrs))

    monkeypatch.setattr(mailer.smtplib, "SMTP", Smtp)
    assert "may only send to" in viewer.post(url, to="a@elsewhere.com").get_data(as_text=True)
    assert "sent to" in viewer.post(url, to="a@example.com, b@example.com", format="pdf", subject="Hi\nBcc: x").get_data(as_text=True)
    msg, to = sent[0]
    assert to == ["a@example.com", "b@example.com"] and msg["Subject"] == "Hi Bcc: x"
    assert [p.get_filename() for p in msg.iter_attachments()] == ["edge-app-01.pdf"]


def cell(page, heading):
    """The text of one column for the first server in the list."""
    heads = re.findall(r"<th[^>]*>(.*?)</th>", page)
    row = re.search(r"<tbody>.*?</tr>", page, re.S).group()
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
    return " | ".join(re.sub(r"<[^>]+>", " ", part).strip() for part in cells[heads.index(heading)].split("</li>"))


def test_list_shows_every_kept_service_with_its_memory(admin, db, host):
    host.data["services"] = [service("svc-%d" % n, "Python", str(7000 + n)) for n in range(12)] + [
        service("orders", "Java", "8080, 8443", 256, 1024), service("batch", "Java", "", None, 512), service("nginx", "Nginx", "80, 443")]
    page = start(admin, db, host.url)
    admin.send(page.request.path, fields_of(page.get_data(as_text=True)))
    text = " ".join(cell(admin.get("/"), "Services and ports").split())
    for n in range(12):
        assert "svc-%d %d Python" % (n, 7000 + n) in text
    assert "orders 8080, 8443 Java, min heap 256 MB, max heap 1 GB" in text
    assert "batch Java, min heap not set, max heap 512 MB" in text and text.endswith("nginx 80, 443 Nginx |")
    assert "more" not in text


def test_overview(admin, viewer, db, host):
    host.data["services"] = [service("orders", "Java", "8080", 1024, 4096, 3072), service("shop.py", "Python", "8200", used=512),
                             service("gone.js", "Node.js", used=700)]
    host.data["memory"].update(total_gb=32.0, used_gb=16.0)
    host.data["disks"][0].update(used_percent=91.0)
    page = start(admin, db, host.url)
    services = "k." + fid(db, "services")
    fields = fields_of(page.get_data(as_text=True))
    assert "tab-overview" not in page.get_data(as_text=True)  # nothing to see before it is saved
    last = [f for f in fields if f[0] == services][-1]
    admin.send(page.request.path, [f for f in fields if f != last])
    page = viewer.get("/servers/%s" % db.servers.find_one()["_id"])
    assert page.index(">Overview</button>") < page.index(">General info</button>")
    part = page[page.index('id="tab-overview"'):page.index('id="tab-1"')]
    words = " ".join(re.sub(r"<[^>]+>", " ", part).split())
    assert "50% 16 GB of 32 GB in use" in words and "Free 16 GB" in words
    assert "orders Java 8080 1 GB 4 GB 3 GB" in words and "shop.py Python 8200 512 MB" in words
    assert "Everything else system and services not kept 12.5 GB" in words and "gone.js" not in words
    assert "12.5% about 1 of 8 cores busy" in words and "/ 91%" in words
    assert "not only the Java heap" in words
    assert "style=" not in part  # the content security policy would block it


def test_config_file_taken_for_a_java_name(admin, viewer, editor, db, added, host):
    """Some hosts send bootstrap.yml as the name of a service. Ticks and typed names must survive a better name."""
    url = "/servers/%s" % added["_id"]
    host.data["services"].append(service("bootstrap.yml", "Java", "8888", used=90))
    editor.post(url + "/read")
    assert "Java on port 8888" in viewer.get(url) and "bootstrap.yml" not in viewer.get(url)

    # Scripts up to 1.2 also send the systemd service
    row = dict(listens_on="", status="Running", user="x")
    host.data["services"] = [dict(row, name="bootstrap.yml", port=8888, unit="settings-api"), dict(row, name="tomcat-orders", port=8080, unit="")]
    host.data["java"] = [dict(name=n, xms_mb=1, xmx_mb=2, memory_used_mb=3, user="x", ports=p, pid=1)
                         for n, p in (("bootstrap.yml", "8888"), ("tomcat-orders", "8080"))]
    editor.post(url + "/read")
    page = viewer.get(url)
    assert "settings-api" in page and "Java on port" not in page and "settings-api 8888" in viewer.get("/?q=settings-api")
    fields = fields_of(editor.get(url + "/edit"))
    editor.send(url + "/edit", fields)
    assert db.servers.find_one()["row_edits"] == {}
    name = next(k for k, v in fields if v == "settings-api")
    fields = fields_of(editor.get(url + "/edit"))
    editor.send(url + "/edit", change(fields, name, "Config server"))
    editor.post(url + "/read")
    assert "Config server" in viewer.get(url)


def test_overview_of_a_manual_server(admin, db):
    page = start(admin, db, "", how="manual")
    fields = [f for f in fields_of(page.get_data(as_text=True)) if f[0] not in ("host", "ip")]
    admin.send(page.request.path, fields + [("host", "db-01"), ("ip", "10.0.0.7")])
    assert "tab-overview" not in admin.get("/servers/%s" % db.servers.find_one()["_id"])


def saved_by_0_2(app, db):
    """A server that version 0.2 saved: system services, two Java services, one row not kept in each list."""
    from pathlib import Path

    from bson import json_util

    from edge import upgrade

    old = json_util.loads((Path(__file__).parent / "saved_by_0_2.json").read_text())
    for name, docs in old.items():
        db[name].delete_many({})
        db[name].insert_many(docs)
    with app.app_context():
        upgrade.run(db)
        first = db.servers.find_one()
        upgrade.run(db)
        assert db.servers.find_one() == first
    return "/servers/%s" % first["_id"]


def kept(db):
    import json

    server, template = db.servers.find_one(), db.templates.find_one()
    field = next(f for f in template["fields"] if f["path"] == ["services"])
    rows = json.loads(server["reading"])["services"]
    return sorted(row["name"] for r, row in zip(shape.list_rows(field, {"services": rows}), rows)
                  if r["key"] in server["keep"][field["id"]])


def test_servers_saved_by_0_2_are_converted(app, admin, viewer, db, host):
    url = saved_by_0_2(app, db)
    assert kept(db) == ["nginx", "orders"]  # billing and geth were unticked, sshd is a system service
    assert "sshd" in admin.get(url)  # in All services
    page = viewer.get(url)
    assert "Total memory used" in page and "Minimum (Xms)" not in page and "Services and ports (2)" in page and "Java services (" not in page and "sshd" not in page
    assert "3 GB" in page and "edited, host says 1 GB" in page  # the edited maximum
    text = cell(admin.get("/"), "What runs here")
    assert "443, 80" in text and "sshd" not in text and "orders" in text
    assert "app-01" not in admin.get("/?q=sshd")

    # A new reading while the host still runs the older script
    host.data["agent"]["version"] = "1.2"
    host.data["java"] = [dict(name="orders", xms_mb=1, xmx_mb=2, memory_used_mb=3, user="x", ports="8080", pid=1)]
    host.data["services"] = [dict(name=n, port=p, listens_on="", status="Running", user="x", unit="")
                             for n, p in (("sshd", 22), ("nginx", 80), ("geth", 8545), ("report-api", 8200))]
    db.servers.update_one({}, {"$set": {"url": host.url}})
    assert "New reading received" in admin.post(url + "/read").get_data(as_text=True)
    assert kept(db) == ["nginx", "orders"]

    # The host now runs the new script, which can tell what report-api is
    del host.data["java"]
    host.data["agent"]["version"] = "1.3"
    host.data["services"] = [service("orders", "Java"), service("billing", "Java"), service("nginx", "Nginx"), service("geth", "Geth"),
                             service("report-api", "Python"), service("quiet-api", "Python"), service("jobs.py", "Python")]
    admin.post(url + "/read")
    assert kept(db) == ["jobs.py", "nginx", "orders", "report-api"]
    host.data["services"].append(service("later.py", "Python"))
    admin.post(url + "/read")
    assert kept(db) == ["jobs.py", "later.py", "nginx", "orders", "report-api"]


def test_unticked_service_is_not_in_the_list(admin, db, host):
    page = start(admin, db, host.url)
    services = "k." + fid(db, "services")
    admin.send(page.request.path, [(k, v) for k, v in fields_of(page.get_data(as_text=True)) if k != services])
    assert "sample-app" not in cell(admin.get("/"), "Services and ports")


def test_super_admin_chooses_the_columns(admin, editor, viewer, db, added):
    assert "Choose columns" in admin.get("/") and "Choose columns" not in editor.get("/")
    for person in (editor, viewer):
        person.get("/admin/list-columns", 403)
    template = db.templates.find_one()

    def shown():
        return [(f["id"], f["table"], [f["table"] and c["table"] for c in f.get("columns", [])])
                for f in db.templates.find_one()["fields"]]

    before = shown()

    fields = fields_of(admin.get("/admin/list-columns"), form="columns-form")
    admin.send("/admin/list-columns", fields)  # saved as it was
    assert shown() == before

    name = lambda *path: "t.%s.%s" % (template["_id"], fid(db, *path))
    off = {"core.nat_ip", "core.ip", name("cpu", "cores")}
    fields = [(k, v) for k, v in fields if k not in off and not k.startswith(name("disks"))]
    page = admin.send("/admin/list-columns", fields + [("core.owner_team", "1"), (name("host", "kernel"), "1")]).get_data(as_text=True)
    assert ">Address</th>" not in page and ">Disks</th>" not in page and "10.0.0.1" not in page
    assert "4.18.0" in page and "DV OPS</span></td>" in page
    assert "Total CPU" not in cell(page, "CPU") and "Used 12.5%" in cell(page, "CPU")
    assert "10.0.0.1" in viewer.get("/servers/%s" % added["_id"])  # still on the server itself
    assert "4.18.0" in viewer.get("/")


def test_terminated_server(admin, editor, viewer, db, added, host):
    url = "/servers/%s" % added["_id"]
    assert "Mark as terminated" in admin.get(url) and "Mark as terminated" not in editor.get(url)
    assert editor.post(url + "/terminate").status_code == 403 and viewer.post(url + "/restore").status_code == 403
    stale = fields_of(editor.get(url + "/edit"))
    assert "marked as terminated" in admin.post(url + "/terminate").get_data(as_text=True)
    first = db.servers.find_one()["terminated"]
    admin.post(url + "/terminate")
    assert db.servers.find_one()["terminated"] == first
    assert "Someone else changed" in editor.send(url + "/edit", stale).get_data(as_text=True)

    asked = len(host.seen)
    assert "Read host now" not in editor.get(url) and "does not read it" in editor.post(url + "/read").get_data(as_text=True)
    assert len(host.seen) == asked
    assert 'class="gone"' in viewer.get("/") and 'class="gone"' in viewer.get("/?status=Terminated")
    assert "No servers match" in viewer.get("/?status=Active")
    book = load_workbook(io.BytesIO(viewer.http.get("/servers.xlsx?status=Terminated").data))
    assert book["Servers"]["I2"].value.startswith("Terminated on")
    assert viewer.http.get(url + "/download?format=pdf").data.startswith(b"%PDF")
    page = start(admin, db, host.url)
    assert "as the terminated server app-01" in admin.send(page.request.path, fields_of(page.get_data(as_text=True))).get_data(as_text=True)

    editor.send(url + "/edit", change(fields_of(editor.get(url + "/edit")), "owner_team", ""))  # still editable
    assert db.servers.find_one()["terminated"] == first
    assert "active again" in admin.post(url + "/restore").get_data(as_text=True)
    assert "New reading received" in editor.post(url + "/read").get_data(as_text=True) and 'class="gone"' not in viewer.get("/")


def test_server_names_are_unique(admin, db, added, host):
    def manual(name, ip):
        page = start(admin, db, "", how="manual")
        fields = [f for f in fields_of(page.get_data(as_text=True)) if f[0] not in ("host", "ip")]
        return admin.send(page.request.path, fields + [("host", name), ("ip", ip)]).get_data(as_text=True)

    link = 'href="/servers/%s">Open that server' % added["_id"]
    host.data["host"].update(hostname="APP-01.other.example.com", ip="10.0.0.2")
    page = start(admin, db, host.url)
    assert "The name APP-01 is already in Edge" in page.get_data(as_text=True)  # before the form is filled in
    done = admin.send(page.request.path, fields_of(page.get_data(as_text=True))).get_data(as_text=True)
    assert "with IP address 10.0.0.1" in done and link in done
    assert "is already in Edge" in manual("App-01", "10.0.0.3") and db.servers.count_documents({}) == 1
    admin.post("/servers/%s/terminate" % added["_id"])
    assert "for the terminated server" in manual("app-01.x", "10.0.0.3")
    admin.post("/servers/%s/restore" % added["_id"])
    assert "app-011 saved" in manual("app-011", "10.0.0.3") and "This name belongs" not in admin.get("/")

    # A host that is renamed can take a free name only
    host.data["host"].update(hostname="app-011", ip="10.0.0.1")
    read = "/servers/%s/read" % added["_id"]
    assert "The name app-011 is already in Edge" in admin.post(read).get_data(as_text=True)
    assert db.servers.find_one({"ip": "10.0.0.1"})["host"] == "app-01"
    host.data["host"]["hostname"] = "app-02"
    assert "New reading received" in admin.post(read).get_data(as_text=True)
    assert "app-01 saved" in manual("app-01", "10.0.0.4")


def test_two_people_saving_one_name(admin, db, added, monkeypatch, host):
    from edge.servers import Servers

    monkeypatch.setattr(Servers, "check_free", lambda *a: None)  # both looked before either saved
    host.data["host"].update(hostname="app-01.x", ip="10.0.0.2")
    page = start(admin, db, host.url)
    assert "Another server has this name" in admin.send(page.request.path, fields_of(page.get_data(as_text=True))).get_data(as_text=True)
    assert db.servers.count_documents({}) == 1
