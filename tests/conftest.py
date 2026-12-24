"""Tests run against a real MongoDB, in a throwaway database.

Start one with: docker run -d -p 127.0.0.1:27018:27017 mongo:5
Another address: EDGE_TEST_MONGO=mongodb://host:port pytest
"""
import copy
import json
import os
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from pymongo import MongoClient

from edge import create_app
from edge.users import UserRepository

MONGO = os.environ.get("EDGE_TEST_MONGO", "mongodb://127.0.0.1:27018")
SAMPLE = json.loads((Path(__file__).parent.parent / "edge" / "sample_reading.json").read_text())
PASSWORD = "correct-horse-1"


def service(name, kind, ports="", xms=None, xmx=None, used=100):
    return {"name": name, "type": kind, "ports": ports, "xms_mb": xms, "xmx_mb": xmx, "memory_used_mb": used,
            "user": "x", "listens_on": "", "pid": 1}


@pytest.fixture
def host():
    """A pretend host script. Change host.data to change the next reading."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.seen.append(dict(self.headers))
            body = self.server.data if isinstance(self.server.data, bytes) else json.dumps(self.server.data).encode()
            self.send_response(self.server.status)
            if self.server.status == 302:
                self.send_header("Location", "http://127.0.0.1:1/")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.data, server.status, server.seen = copy.deepcopy(SAMPLE), 200, []
    server.data["host"].update(hostname="app-01", ip="10.0.0.1")
    server.data["services"] += [service("tomcat-orders", "Java", "8080", 1024, 4096)]
    server.url = "http://127.0.0.1:%d/edge" % server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def app(host):
    name = "edge_test_" + uuid.uuid4().hex[:10]
    app = create_app(config_path="/nonexistent", overrides={
        "app": {"secret_key": "test"}, "mongo": {"uri": MONGO, "db_name": name},
        "agent": {"token": "sesame", "port": host.server_port, "timeout_seconds": 3},
        "bootstrap_admin": {"username": "admin", "password": PASSWORD}})
    db = app.extensions["mongo_db"]
    db.users.update_many({}, {"$set": {"must_change_password": False}})
    repo = UserRepository(db)
    repo.create("editor", PASSWORD, "editor")
    repo.create("viewer", PASSWORD, "viewer")
    yield app
    MongoClient(MONGO).drop_database(name)


class Browser:
    """Signs in and posts forms the way a person does: with every field the page holds."""

    def __init__(self, app, who):
        self.http, self.app = app.test_client(), app
        page = self.http.get("/login").get_data(as_text=True)
        res = self.http.post("/login", data={"username": who, "password": PASSWORD, "csrf_token": token(page)})
        assert res.status_code == 302, res.get_data(as_text=True)

    def get(self, url, code=200):
        res = self.http.get(url)
        assert res.status_code == code, (url, res.status_code)
        return res.get_data(as_text=True)

    def post(self, path, /, follow=True, **data):
        page = self.http.get("/password").get_data(as_text=True)
        return self.http.post(path, data=dict(data, csrf_token=token(page)), follow_redirects=follow)

    def send(self, url, fields):
        page = self.http.get("/password").get_data(as_text=True)
        from werkzeug.datastructures import MultiDict

        data = MultiDict(fields)
        data["csrf_token"] = token(page)
        return self.http.post(url, data=data, follow_redirects=True)


def token(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def fields_of(page, form="server-form"):
    """[(name, value)] that a browser would send for one form."""
    from html.parser import HTMLParser

    class Reader(HTMLParser):
        def __init__(self):
            super().__init__()
            self.on, self.out, self.select, self.first, self.area, self.skip = False, [], None, None, None, 0

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and a.get("id") == form:
                self.on = True
            if tag == "template":
                self.skip += 1
            if not self.on or self.skip:
                return
            if tag == "input" and a.get("name") and (a.get("type") not in ("checkbox", "radio") or "checked" in a):
                self.out.append((a["name"], a.get("value", "")))
            elif tag == "select":
                self.select, self.first = a.get("name"), None
            elif tag == "option" and self.select:
                if self.first is None:
                    self.first = a.get("value", "")
                if "selected" in a:
                    self.first = a.get("value", "")
            elif tag == "textarea":
                self.out.append((a.get("name"), ""))

        def handle_endtag(self, tag):
            if tag == "template":
                self.skip -= 1
            if tag == "select" and self.on and self.select:
                self.out.append((self.select, self.first or ""))
                self.select = None
            if tag == "form":
                self.on = False

    reader = Reader()
    reader.feed(page)
    return reader.out


@pytest.fixture
def admin(app):
    return Browser(app, "admin")


@pytest.fixture
def editor(app):
    return Browser(app, "editor")


@pytest.fixture
def viewer(app):
    return Browser(app, "viewer")


@pytest.fixture
def db(app):
    return app.extensions["mongo_db"]


@pytest.fixture
def added(admin, db, host):
    """app-01, added through its URL with everything kept."""
    page = start(admin, db, host.url)
    fields = fields_of(page.get_data(as_text=True))
    done = admin.send(page.request.path, fields)
    assert "app-01 saved" in done.get_data(as_text=True)
    return db.servers.find_one({"host": "app-01"})


def start(browser, db, url, how="url", **extra):
    data = {"url": url, "template": str(db.templates.find_one()["_id"]), "server_type": "Application",
            "sub_type": "Tomcat", "environment": "Production", "owner_team": "DV OPS"}
    data.update(extra)
    return browser.post("/servers/add/" + how, **data)
