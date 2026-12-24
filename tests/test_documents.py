import io

from openpyxl import load_workbook

from edge import upgrade
from edge.names import short

from .conftest import fields_of, service, start


def upload(browser, server, name, file_name="guide.pdf", data=b"%PDF hello"):
    return browser.post("/servers/%s/documents" % server["_id"], name=name, file=(io.BytesIO(data), file_name)).get_data(as_text=True)


def add(admin, db, host, name, ip, environment="Production"):
    host.data["host"].update(hostname=name, ip=ip)
    page = start(admin, db, host.url, environment=environment)
    done = admin.send(page.request.path, fields_of(page.get_data(as_text=True)))
    assert " saved" in done.get_data(as_text=True)
    return db.servers.find_one({"ip": ip})


def test_short_names(admin, viewer, db, host):
    assert [short(n) for n in ("a-1.b.c", "a-1", "10.0.0.1", "", ".x")] == ["a-1", "a-1", "10.0.0.1", "", ".x"]
    one = add(admin, db, host, "app-09.dept.example.com", "10.0.0.9")
    url = "/servers/%s" % one["_id"]
    page = viewer.get(url)
    assert page.count("app-09.dept") == 1 and 'title="app-09.dept.example.com"' in page  # only when pointed at
    assert "app-09" in viewer.get("/?q=dept.example") and one["host"] == "app-09.dept.example.com"
    res = viewer.http.get(url + "/download?format=xlsx")
    assert "edge-app-09.xlsx" in res.headers["Content-Disposition"]
    assert load_workbook(io.BytesIO(res.data))["General info"]["B2"].value == "app-09"
    assert "app-09.dept" not in admin.get("/admin/audit")

    # Saved before names had to be unique
    other = add(admin, db, host, "app-10.other.example.com", "10.0.0.10")
    db.servers.update_one({"_id": other["_id"]}, {"$set": {"host": "app-09.other.example.com", "short_lower": "app-09"}, "$unset": {"name_key": 1}})
    upgrade.run(db)
    assert "name_key" not in db.servers.find_one({"_id": other["_id"]})
    page = viewer.get("/")
    assert "app-09 (10.0.0.9)" in page and "app-09 (10.0.0.10)" in page
    assert "This name belongs to more than one server" in page and page.count("Same name") == 2
    admin.send(url + "/edit", fields_of(admin.get(url + "/edit")))
    assert db.servers.find_one({"ip": "10.0.0.9"})["host"] == "app-09.dept.example.com"


def test_export_follows_the_filters(admin, viewer, db, host):
    host.data["services"].append(service("=cmd()", "Python", "9"))
    add(admin, db, host, "one.x", "10.0.0.1")
    add(admin, db, host, "two.x", "10.0.0.2", "UAT")
    assert "/servers.xlsx?q=&amp;type=&amp;env=UAT&amp;status=" in viewer.get("/?env=UAT")
    res = viewer.http.get("/servers.xlsx?env=UAT")
    assert "edge-servers-UAT-" in res.headers["Content-Disposition"]
    book = load_workbook(io.BytesIO(res.data))
    rows = [[c.value for c in r] for r in book["Servers"]]
    assert [r[0] for r in rows] == ["Server", "two"] and rows[1][5] == "UAT"
    assert rows[1][rows[0].index("CPU: Used (%)")] == 12.5
    services = [[c.value for c in r] for r in book["Services and ports"]]
    assert services[1][:5] == ["two", "10.0.0.2", "UAT", "Active", "sample-app"] and services[-1][4] == "=cmd()"
    assert book["Services and ports"].cell(len(services), 5).data_type == "s" and "sshd" not in str(services)
    assert len(list(load_workbook(io.BytesIO(viewer.http.get("/servers.xlsx").data))["Servers"])) == 3


def test_documents(admin, editor, viewer, db, added):
    url = "/servers/%s" % added["_id"]
    assert "Install guide added" in upload(editor, added, "Install guide")
    assert "already has a document" in upload(editor, added, "install GUIDE")
    for name, file_name, data, message in (("x", "page.html", b"x", "does not take this type"), ("x", "noend", b"x", "does not take"),
                                           ("", "a.pdf", b"x", "Give the document a name"), ("x", "a.pdf", b"", "is empty")):
        assert message in upload(editor, added, name, file_name, data)
    big = editor.http.post(url + "/documents", data={"name": "x", "file": (io.BytesIO(b"x" * (27 * 1024 * 1024)), "a.zip")})
    assert big.status_code == 413
    assert db["document_files.files"].count_documents({}) == 1
    assert "Large added" in upload(editor, added, "Large", "a.zip", b"y" * (9 * 1024 * 1024))
    assert viewer.post(url + "/documents", name="x").status_code == 403

    page = viewer.get(url)
    assert "Documents (2)" in page and "9.0 MB" in page and ">Upload</button>" not in page and ">Delete</button>" not in page
    doc = db.documents.find_one({"name": "Install guide"})
    res = viewer.http.get("/documents/%s" % doc["_id"])
    assert res.data == b"%PDF hello" and res.headers["Content-Disposition"].startswith("attachment") and "Install guide.pdf" in res.headers["Content-Disposition"]
    assert res.headers["X-Content-Type-Options"] == "nosniff" and res.mimetype == "application/octet-stream"

    for q, found in (("", 2), ("guide", 1), ("app-01", 2), ("app-01 large", 1), ("10.0.0.1", 2), ("nothing", 0)):
        assert viewer.get("/artifacts?q=" + q).count(">Download</a>") == found, q

    assert viewer.post("/documents/%s/delete" % doc["_id"]).status_code == 403
    upload(admin, added, "From admin")
    other = db.documents.find_one({"name": "From admin"})
    assert editor.post("/documents/%s/delete" % other["_id"]).status_code == 403
    assert "Install guide deleted" in editor.post("/documents/%s/delete" % doc["_id"], back="artifacts").get_data(as_text=True)
    admin.post(url + "/delete")
    assert not db.documents.count_documents({}) and not db["document_files.chunks"].count_documents({})


def test_search_everything(admin, editor, viewer, db, added, host):
    upload(editor, added, "Runbook")
    editor.post("/servers/%s/notes" % added["_id"], note="Patching on Sunday <b>")
    for q, group, text in (("app-01", "Servers", "app-01"), ("10.0.0.1", "Servers", "app-01"), ("8080", "Services and ports", "tomcat-orders"),
                           ("tomcat app-01", "Services and ports", "tomcat-orders"), ("runbook", "Documents", "Runbook"),
                           ("SUNDAY patching", "Notes", "&lt;b&gt;"), ("4.18", "Server details", "Kernel")):
        page = viewer.get("/search?q=" + q)
        assert "<h2>" + group in page and text in page.split("<h2>" + group)[1], q
    assert "Nothing found" in viewer.get("/search?q=sshd") and "Nothing found" in viewer.get("/search?q=.*")
    assert "<h2>All services" in admin.get("/search?q=sshd")
    assert "Standard Linux" in admin.get("/search?q=standard") and "Standard Linux" not in viewer.get("/search?q=standard")
    assert "Search Edge" in viewer.get("/search")


def test_servers_saved_before_0_5(app, admin, viewer, db, added):
    before = db.servers.find_one()
    db.servers.update_one({}, {"$set": {"format": 2}, "$unset": {"short_lower": 1, "search_all": 1}})
    with app.app_context():
        upgrade.run(db)
    assert db.servers.find_one() == before and "All services" in admin.get("/search?q=sshd")
