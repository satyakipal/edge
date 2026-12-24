import io

from openpyxl import load_workbook

from edge import shape

from .conftest import fields_of, start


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


def test_only_ticked_rows_are_kept_and_stay_kept(admin, db, host):
    page = start(admin, db, host.url)
    fields = fields_of(page.get_data(as_text=True))
    services = fid(db, "services")
    sshd = next(v for k, v in fields if k == "k." + services)  # first row
    fields = [(k, v) for k, v in fields if (k, v) != ("k." + services, sshd)]
    admin.send(page.request.path, fields)
    server = db.servers.find_one()
    view = admin.get("/servers/%s" % server["_id"])
    assert "tomcat-orders" in view and "sshd" not in view

    host.data["services"].append({"name": "newcomer", "port": 99, "listens_on": "", "status": "Running", "user": "x", "unit": ""})
    assert "New reading received" in admin.post("/servers/%s/read" % server["_id"]).get_data(as_text=True)
    view = admin.get("/servers/%s" % server["_id"])
    assert "newcomer" not in view and "sshd" not in view
    assert "newcomer" in admin.get("/servers/%s/edit" % server["_id"])  # a Super Admin can tick it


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
    assert "svc-orders" in view and "edited, host says tomcat" in view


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
    assert [c.value for c in book["Services and ports"][3]][:2] == ["tomcat-orders", 8080]
    assert "Notes" not in load_workbook(io.BytesIO(viewer.http.get(url + "/download?format=xlsx").data)).sheetnames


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
    import re

    heads = re.findall(r"<th[^>]*>(.*?)</th>", page)
    row = re.search(r"<tbody>.*?</tr>", page, re.S).group()
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
    return " | ".join(re.sub(r"<[^>]+>", " ", part).strip() for part in cells[heads.index(heading)].split("</li>"))


def test_list_shows_every_kept_service_with_its_memory(admin, db, host):
    def service(name, port):
        return {"name": name, "port": port, "listens_on": "0.0.0.0", "status": "Running", "user": "x", "unit": ""}

    def java(name, ports, xms, xmx, pid):
        return {"name": name, "xms_mb": xms, "xmx_mb": xmx, "memory_used_mb": 9, "user": "x", "ports": ports, "pid": pid}

    host.data["services"] = [service("svc-%d" % n, 7000 + n) for n in range(12)] + [
        service("orders", 8080), service("orders", 8443), service("orders", 9090), service("idle", None)]
    host.data["java"] = [java("orders", "8080, 8443", 256, 1024, 1), java("orders", "9090", None, 2048, 2), java("batch", "", 512, 512, 3)]
    page = start(admin, db, host.url)
    admin.send(page.request.path, fields_of(page.get_data(as_text=True)))
    text = " ".join(cell(admin.get("/"), "Services and ports").split())
    for n in range(12):
        assert "svc-%d %d" % (n, 7000 + n) in text
    assert "orders 8080, 8443 Min 256 MB, max 1 GB" in text
    assert "orders 9090 Min not set, max 2 GB" in text and "batch Min 512 MB, max 512 MB" in text and "idle" in text
    assert "more" not in text and "<th scope=\"col\">Java services</th>" not in admin.get("/")


def test_unticked_service_is_not_in_the_list(admin, db, host):
    page = start(admin, db, host.url)
    services = "k." + fid(db, "services")
    admin.send(page.request.path, [(k, v) for k, v in fields_of(page.get_data(as_text=True)) if k != services])
    assert "sshd" not in cell(admin.get("/"), "Services and ports")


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
