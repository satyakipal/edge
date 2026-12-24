import re

import pytest

from edge import shape
from edge.config import ConfigError, load_config

from .conftest import PASSWORD, fields_of, start, token

ADMIN_PAGES = ["/admin/templates", "/admin/lists", "/admin/users", "/admin/audit", "/servers/add", "/servers/add/url"]


def test_roles(admin, editor, viewer, added, app):
    url = "/servers/%s" % added["_id"]
    for page in ADMIN_PAGES:
        admin.get(page)
        editor.get(page, 403)
        viewer.get(page, 403)
    viewer.get(url + "/edit", 403)
    assert viewer.post(url + "/read").status_code == 403
    assert editor.post(url + "/delete").status_code == 403
    assert "Edit server" not in viewer.get(url) and "Delete server" not in editor.get(url)
    assert app.test_client().get(url).status_code == 302
    assert app.test_client().get("/healthz").json == {"status": "ok"}


def test_forms_need_their_token(admin, added):
    assert admin.http.post("/servers/%s/delete" % added["_id"]).status_code == 400


def test_delete(admin, db, added):
    assert "app-01 deleted" in admin.post("/servers/%s/delete" % added["_id"]).get_data(as_text=True)
    assert db.servers.count_documents({}) == 0


def test_template_from_any_api(admin, db, host):
    host.data = {"serverName": "x9", "primary": {"ip": "10.9.9.9"}, "queue.depth": 4, "disk": {"free_gb": 5},
                 "apps": [{"title": "a", "size_mb": 2048}, {"title": "b", "size_mb": 10, "extra": {"k": 1}}],
                 "tags": ["blue", "green"]}
    page = admin.post("/admin/templates", name="Other API", url=host.url)
    html = page.get_data(as_text=True)
    assert "fields found" in html and "queue.depth" in html
    template = db.templates.find_one({"name": "Other API"})
    fields = dict(fields_of(html, "template-form"))
    fields["identity.host"] = shape.field_id(["serverName"])
    fields["table." + shape.field_id(["queue.depth"])] = "1"
    fields["label." + shape.field_id(["queue.depth"])] = "Waiting"
    fields["table." + shape.field_id(["apps"])] = "1"
    del fields["keep." + shape.field_id(["tags"])]
    admin.send("/admin/templates/%s" % template["_id"], fields)
    start_page = start(admin, db, host.url, template=str(template["_id"]))
    text = start_page.get_data(as_text=True)
    assert "10.9.9.9" in text and "x9" in text and "blue" not in text and "Waiting" in text
    admin.send(start_page.request.path, fields_of(text))
    assert re.search(r">[A-Z][^<]* 4<", admin.get("/"))  # a number shows with its name
    # A template in use stays; new fields from a later reading arrive unticked.
    assert "can&#39;t be removed" in admin.post("/admin/templates/%s/delete" % template["_id"]).get_data(as_text=True)
    host.data["fresh"] = 1
    assert "1 new field found" in admin.post("/admin/templates/%s/refresh" % template["_id"], url=host.url).get_data(as_text=True)
    assert not next(f for f in db.templates.find_one({"_id": template["_id"]})["fields"] if f["path"] == ["fresh"])["keep"]


def test_saving_a_template_unchanged_changes_nothing(admin, db):
    before = db.templates.find_one()
    url = "/admin/templates/%s" % before["_id"]
    admin.send(url, fields_of(admin.get(url), "template-form"))
    after = db.templates.find_one()
    assert after["fields"] == before["fields"] and after["identity"] == before["identity"]


def test_own_dropdown_field(admin, editor, db, added):
    admin.post("/admin/lists", do="new_list", name="Location")
    doc = db.lists.find_one({"name": "Location"})
    for value in ("zurich", "Abu Dhabi", "Dubai"):
        admin.post("/admin/lists/%s" % doc["_id"], do="add", value=value)
    page = admin.get("/admin/lists/%s" % doc["_id"])
    assert page.index("Abu Dhabi") < page.index("Dubai") < page.index("zurich")
    template = db.templates.find_one()
    url = "/admin/templates/%s" % template["_id"]
    admin.send(url, dict(fields_of(admin.get(url), "template-form"), own_label="Location", own_list="Location"))
    own = next(f for f in db.templates.find_one()["fields"] if f["source"] == "own")
    edit = "/servers/%s/edit" % added["_id"]
    editor.send(edit, dict(fields_of(editor.get(edit)), **{"f." + own["id"]: "Dubai"}))
    admin.post("/admin/lists/%s" % doc["_id"], do="rename", value="Dubai", new="Dubai South")
    assert "Dubai South" in editor.get("/servers/%s" % added["_id"])
    assert "from its list" in editor.send(edit, dict(fields_of(editor.get(edit)), **{"f." + own["id"]: "Mars"})).get_data(as_text=True)


def test_dropdown_rules(admin, db, added):
    types = db.lists.find_one({"name": "Server type"})
    subs = db.lists.find_one({"name": "Server sub type"})
    url = "/admin/lists/%s" % types["_id"]
    assert "already in this list" in admin.post(url, do="add", value="application").get_data(as_text=True)
    assert "not removed" in admin.post(url, do="remove", value="Application").get_data(as_text=True)
    admin.post(url, do="rename", value="Application", new="App server")
    server = db.servers.find_one()
    assert server["server_type"] == "App server" and server["sub_type"] == "Tomcat"
    assert "Tomcat" in admin.get("/admin/lists/%s?parent=App+server" % subs["_id"])
    admin.post("/admin/lists/%s" % subs["_id"], do="rename", value="Tomcat", new="Apache Tomcat", parent="App server")
    assert db.servers.find_one()["sub_type"] == "Apache Tomcat"
    assert "app-01" in admin.get("/?type=App+server")


def test_users_and_first_sign_in(admin, app):
    admin.post("/admin/users", username="nina", display_name="Nina", role="viewer", password="temporary-1")
    http = app.test_client()
    http.post("/login", data={"username": "nina", "password": "temporary-1", "csrf_token": token(http.get("/login").get_data(as_text=True))})
    assert http.get("/").headers["Location"] == "/password"
    page = http.get("/password").get_data(as_text=True)
    http.post("/password", data={"current_password": "temporary-1", "new_password": "my-own-pass-2",
                                 "confirm_password": "my-own-pass-2", "csrf_token": token(page)})
    assert http.get("/").status_code == 200


def test_last_admin_and_lockout(admin, app, db):
    me = db.users.find_one({"username": "admin"})
    assert "your own" in admin.post("/admin/users/%s" % me["_id"], role="viewer", active="1").get_data(as_text=True)
    http = app.test_client()
    for _ in range(9):
        page = http.get("/login").get_data(as_text=True)
        res = http.post("/login", data={"username": "viewer", "password": "wrong", "csrf_token": token(page)})
    assert "Too many attempts" in res.get_data(as_text=True)
    res = http.post("/login?next=//evil.example", data={"username": "editor", "password": PASSWORD, "csrf_token": token(res.get_data(as_text=True))})
    assert res.headers["Location"] == "/"


def test_pulse_database_is_refused():
    with pytest.raises(ConfigError):
        load_config("/nonexistent", environ={"EDGE__MONGO__DB_NAME": "Pulse"})


def test_workers_starting_together(app):
    """Several Gunicorn workers create the first records at the same moment."""
    from concurrent.futures import ThreadPoolExecutor

    from edge import create_app

    cfg = app.config["EDGE"]
    db = app.extensions["mongo_db"]
    for name in ("users", "lists", "templates"):
        db[name].delete_many({})
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda _: create_app("/nonexistent", overrides=cfg), range(6)))
    assert db.users.count_documents({}) == 1 and db.lists.count_documents({}) == 4
    assert db.templates.count_documents({}) == 1
