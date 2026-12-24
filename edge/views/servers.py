"""Server Infrastructure: list, add, view, edit, notes, download and email."""
import io
import json

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for)
from flask_login import current_user, login_required
from markupsafe import Markup

from .. import audit, exports, mailer, names, overview, shape, timefmt, upgrade
from ..db import get_db, oid, utcnow
from ..documents import Documents
from ..fetch import FetchError, fetch_json
from ..list_columns import core_shown
from ..lists import ENV, OWNER, TYPE, Lists
from ..rbac import EDITOR, SUPER_ADMIN, is_super_admin, role_required
from ..servers import STATUS, ServerError, Servers
from ..templates_store import Templates

bp = Blueprint("servers", __name__)
SIZES = (10, 25, 50)
MAX_NOTE = 4000
FILTERS = ("q", "type", "env", "status")


def _choices() -> dict:
    lists = Lists(get_db())
    return {"server_type": lambda: lists.values(TYPE), "sub_type": lambda parent: lists.sub_types().get(parent, []),
            "environment": lambda: lists.values(ENV), "owner_team": lambda: lists.values(OWNER),
            "list": lists.values}


def _options(template=None) -> dict:
    """Dropdown values for the form."""
    lists = Lists(get_db())
    own = {f["list"] for f in (template or {}).get("fields", []) if f.get("list")}
    return {"server_type": lists.values(TYPE), "sub_types": lists.sub_types(), "environment": lists.values(ENV),
            "owner_team": lists.values(OWNER), "lists": {name: lists.values(name) for name in own}}


def _problem(exc: Exception) -> None:
    """Show what went wrong, with a link to the server that is in the way."""
    other = getattr(exc, "server", None)
    flash(Markup('{} <a href="{}">Open that server</a>').format(str(exc), url_for("servers.view", server_id=other["_id"]))
          if other else str(exc), "error")


def _server(server_id) -> tuple:
    doc = Servers(get_db()).get(server_id) or abort(404)
    return doc, Templates(get_db()).get(doc["template_id"]) or abort(404)


def _notes(doc: dict) -> list:
    return list(get_db().notes.find({"server_id": doc["_id"]}).sort("at", -1))


def _form(doc, template, mode, **extra):
    tabs = shape.display(doc, template)
    shown = dict(doc, host=names.label(doc), full_host=doc["host"]) if extra["locked"]["host"] else doc
    return render_template("server_form.html", active="add" if mode == "new" else "list", server=shown, mode=mode,
                           tabs=tabs, every=shape.all_services(doc, template)
                           if mode == "view" and is_super_admin(current_user) else None, ov=overview.build(tabs) if mode == "view" else None, options=_options(template),
                           notes=_notes(doc) if doc.get("_id") else [], docs=Documents(get_db()).of(doc) if mode == "view" else [],
                           mail_on=mailer.enabled(current_app.config["EDGE"]),
                           page_title=shown["host"] or "Add manually", **extra)


# ---- list ----
@bp.route("/")
@login_required
def index():
    db = get_db()
    args = {k: request.args.get(k, "") for k in FILTERS}
    size = request.args.get("size", 25, type=int)
    result = Servers(db).find(*args.values(), request.args.get("page", 1, type=int),
                              size if size in SIZES else 25)
    templates = {t["_id"]: t for t in Templates(db).all()}
    used = [templates[i] for i in templates if any(s["template_id"] == i for s in result["rows"])]
    rows = [(s, shape.table_cells(shape.display(s, templates[s["template_id"]]))) for s in result["rows"]
            if s["template_id"] in templates]
    return render_template("servers.html", active="list", page_title="List servers", args=args, result=result, rows=rows,
                           groups=shape.table_groups(used), types=Lists(db).values(TYPE), envs=Lists(db).values(ENV),
                           core=core_shown(db), shared=sorted(names.shared()), statuses=STATUS, sizes=SIZES, any_server=bool(db.servers.estimated_document_count()),
                           mail_on=mailer.enabled(current_app.config["EDGE"]))


@bp.route("/servers.xlsx")
@login_required
def export():
    """The servers of the list, with its filters, as an Excel file."""
    args = [request.args.get(k, "") for k in FILTERS]
    templates = {t["_id"]: t for t in Templates(get_db()).all()}
    rows = [(dict(s, host=names.label(s)), shape.display(s, templates[s["template_id"]]))
            for s in Servers(get_db()).matching(*args) if s["template_id"] in templates]
    name = "edge-servers%s-%s.xlsx" % ("-" + exports.safe(args[2]) if args[2] else "", timefmt.now_local().strftime("%Y-%m-%d"))
    audit.record("Server list exported", "%d servers" % len(rows), ", ".join(filter(None, args)))
    return send_file(io.BytesIO(exports.server_list(rows)), mimetype=exports.TYPES["xlsx"][1], as_attachment=True, download_name=name)


# ---- add ----
@bp.route("/servers/add")
@role_required(SUPER_ADMIN)
def choose():
    return render_template("add_choose.html", active="add", page_title="Add server")


def _base(form) -> dict:
    choices = _choices()
    base = {k: form.get(k, "") for k in ("server_type", "sub_type", "environment", "owner_team")}
    if not base["server_type"] or base["server_type"] not in choices["server_type"]():
        raise ServerError("Choose a server type.")
    if base["sub_type"] and base["sub_type"] not in choices["sub_type"](base["server_type"]):
        raise ServerError("Choose a sub type of %s." % base["server_type"])
    for key in ("environment", "owner_team"):
        if base[key] and base[key] not in choices[key]():
            raise ServerError("Choose %s from its list." % key.replace("_", " "))
    return base


@bp.route("/servers/add/<how>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def add(how):
    if how not in ("url", "manual"):
        abort(404)
    db = get_db()
    if request.method == "POST":
        try:
            template = Templates(db).get(request.form.get("template")) or None
            if template is None:
                raise ServerError("Choose a template.")
            base, data, url = _base(request.form), None, ""
            if how == "url":
                url = request.form.get("url", "").strip()
                data = fetch_json(url, current_app.config["EDGE"])
            draft = db.readings.insert_one({"at": utcnow(), "user": current_user.username, "url": url, "base": base,
                                            "template_id": template["_id"],
                                            "data": json.dumps(data) if data is not None else None}).inserted_id
            return redirect(url_for("servers.check", draft_id=draft))
        except (ServerError, FetchError) as exc:
            _problem(exc)
    return render_template("add_start.html", active="add", how=how, options=_options(), templates=Templates(db).all(),
                           values=request.form, page_title="Add through URL" if how == "url" else "Add manually")


@bp.route("/servers/new/<draft_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def check(draft_id):
    db = get_db()
    draft = db.readings.find_one({"_id": oid(draft_id), "user": current_user.username})
    template = Templates(db).get(draft["template_id"]) if draft else None
    if template is None:
        flash("That reading has expired. Fetch the details again.", "error")
        return redirect(url_for("servers.choose"))
    data = upgrade.reading(json.loads(draft["data"])) if draft["data"] else None
    doc = Servers.draft(template, draft["base"], data, draft["url"])
    if request.method == "POST":
        locked = {"host": bool(doc["host"]), "ip": bool(doc["ip"])}
        try:
            doc = Servers(db).create(doc, template, request.form, current_user.username, _choices())
        except ServerError as exc:
            _problem(exc)
            return _form(doc, template, "new", locked=locked)
        note = request.form.get("note", "").strip()
        if note:
            _add_note(doc, note)
        db.readings.delete_one({"_id": draft["_id"]})
        audit.record("Server added", names.label(doc), "%s, %s" % (doc["ip"], "through URL" if data is not None else "manually"))
        flash("%s saved" % names.label(doc), "success")
        return redirect(url_for("servers.index"))
    try:  # say so before anyone fills in the form
        Servers(db).check_free(doc["host"], doc["ip"])
    except ServerError as exc:
        _problem(exc)
    return _form(doc, template, "new", locked={"host": bool(doc["host"]), "ip": bool(doc["ip"])})


# ---- one server ----
@bp.route("/servers/<server_id>")
@login_required
def view(server_id):
    doc, template = _server(server_id)
    return _form(doc, template, "view", locked={"host": True, "ip": True})


@bp.route("/servers/<server_id>/edit", methods=["GET", "POST"])
@role_required(EDITOR)
def edit(server_id):
    doc, template = _server(server_id)
    if request.method == "POST":
        try:
            changed = Servers(get_db()).update(doc, template, request.form, is_super_admin(current_user),
                                               current_user.username, _choices())
        except ServerError as exc:
            _problem(exc)
            return _form(doc, template, "edit", locked={"host": True, "ip": True}, version=request.form.get("version"))
        if changed:
            audit.record("Server changed", names.label(doc), ", ".join(changed))
        flash("%s saved" % names.label(doc), "success")
        return redirect(url_for("servers.view", server_id=doc["_id"]))
    return _form(doc, template, "edit", locked={"host": True, "ip": True})


@bp.route("/servers/<server_id>/read", methods=["POST"])
@role_required(EDITOR)
def read_now(server_id):
    doc, template = _server(server_id)
    if doc["source"] != "url":
        abort(404)
    if doc.get("terminated"):
        flash("This server is terminated, so Edge does not read it. A Super Admin can restore it.", "error")
        return redirect(url_for("servers.view", server_id=doc["_id"]))
    servers = Servers(get_db())
    try:
        servers.reread(doc, template, fetch_json(doc["url"], current_app.config["EDGE"]), current_user.username)
        audit.record("Host read", names.label(doc))
        flash("New reading received. Edited values were kept.", "success")
    except (FetchError, ServerError) as exc:
        servers.read_failed(doc, str(exc))
        _problem(exc)
    return redirect(url_for("servers.view", server_id=doc["_id"]))


@bp.route("/servers/<server_id>/services", methods=["POST"])
@role_required(SUPER_ADMIN)
def services(server_id):
    doc, template = _server(server_id)
    try:
        if Servers(get_db()).choose_services(doc, template, request.form, current_user.username):
            audit.record("Services chosen", names.label(doc))
        flash("Services and ports updated", "success")
    except ServerError as exc:
        _problem(exc)
    return redirect(url_for("servers.view", server_id=doc["_id"], _anchor="tab-all"))


@bp.route("/servers/<server_id>/<any(terminate, restore):what>", methods=["POST"])
@role_required(SUPER_ADMIN)
def lifecycle(server_id, what):
    servers = Servers(get_db())
    doc = servers.get(server_id) or abort(404)
    if servers.terminate(doc, current_user.username) if what == "terminate" else servers.restore(doc):
        done = "terminated" if what == "terminate" else "restored"
        audit.record("Server " + done, names.label(doc), doc["ip"])
        flash("%s is %s" % (names.label(doc), "marked as terminated" if what == "terminate" else "active again"), "success")
    return redirect(url_for("servers.view", server_id=doc["_id"]))


@bp.route("/servers/<server_id>/delete", methods=["POST"])
@role_required(SUPER_ADMIN)
def delete(server_id):
    doc = Servers(get_db()).get(server_id) or abort(404)
    name = names.label(doc)
    Servers(get_db()).remove(doc)
    audit.record("Server deleted", name, doc["ip"])
    flash("%s deleted" % name, "success")
    return redirect(url_for("servers.index"))


def _add_note(doc: dict, text: str) -> None:
    get_db().notes.insert_one({"server_id": doc["_id"], "text": text[:MAX_NOTE], "at": utcnow(),
                               "by": current_user.username, "by_name": current_user.display_name})
    audit.record("Note added", names.label(doc))


@bp.route("/servers/<server_id>/notes", methods=["POST"])
@role_required(EDITOR)
def add_note(server_id):
    doc = Servers(get_db()).get(server_id) or abort(404)
    text = request.form.get("note", "").strip()
    if text:
        _add_note(doc, text)
        flash("Note added", "success")
    else:
        flash("Write a note first.", "error")
    return redirect(url_for("servers.view", server_id=doc["_id"], _anchor="tab-notes"))


# ---- share ----
def _file(doc: dict, template: dict, source) -> tuple:
    kind = source.get("format", "pdf")
    if kind not in exports.TYPES:
        abort(400)
    notes = _notes(doc) if source.get("notes") else []
    doc = dict(doc, host=names.label(doc))
    return exports.file_name(doc, kind), exports.TYPES[kind][1], exports.build(kind, doc, shape.display(doc, template), notes)


@bp.route("/servers/<server_id>/download")
@login_required
def download(server_id):
    doc, template = _server(server_id)
    name, mime, data = _file(doc, template, request.args)
    audit.record("Details downloaded", names.label(doc), name)
    return send_file(io.BytesIO(data), mimetype=mime, as_attachment=True, download_name=name)


@bp.route("/servers/<server_id>/email", methods=["POST"])
@login_required
def email(server_id):
    doc, template = _server(server_id)
    cfg = current_app.config["EDGE"]
    try:
        to = mailer.recipients(cfg, request.form.get("to", ""))
        name, mime, data = _file(doc, template, request.form)
        subject = request.form.get("subject", "").strip() or "Server details: %s" % names.label(doc)
        body = "%s sent you the details of %s (%s) from Edge. They are in the attached file.\n" % (
            current_user.display_name, names.label(doc), doc["ip"])
        mailer.send(cfg, to, subject, body, current_user.email, name, mime, data)
        audit.record("Details emailed", names.label(doc), ", ".join(to))
        flash("Details of %s sent to %s" % (names.label(doc), ", ".join(to)), "success")
    except mailer.MailError as exc:
        _problem(exc)
    return redirect(url_for("servers.view", server_id=doc["_id"]) if request.form.get("back") == "view"
                    else url_for("servers.index"))
