"""Administration, for Super Admins: templates, dropdown lists, users and the audit trail."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import audit, list_columns, names, shape
from ..db import get_db
from ..fetch import FetchError, fetch_json
from ..lists import SUB, TYPE, ListError, Lists
from ..rbac import ROLES, SUPER_ADMIN, role_required
from ..templates_store import TemplateError, Templates
from ..users import UserError, UserRepository

bp = Blueprint("admin", __name__, url_prefix="/admin")


# ---- templates ----
@bp.route("/templates", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def templates():
    store = Templates(get_db())
    if request.method == "POST":
        url = request.form.get("url", "").strip()
        try:
            doc = store.create(request.form.get("name", ""), url, fetch_json(url, current_app.config["EDGE"]),
                               current_user.username)
            audit.record("Template created", doc["name"], url)
            flash("%d fields found. Choose which to keep, then save." % len(doc["fields"]), "success")
            return redirect(url_for("admin.template", template_id=doc["_id"]))
        except (FetchError, TemplateError) as exc:
            flash(str(exc), "error")
    rows = [(t, store.used_by(t), sum(1 for f in t["fields"] if f["keep"]), sum(1 for f in t["fields"] if f["keep"] and f["table"]))
            for t in store.all()]
    return render_template("templates.html", active="templates", rows=rows, values=request.form,
                           page_title="Server templates")


@bp.route("/templates/<template_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def template(template_id):
    store, lists = Templates(get_db()), Lists(get_db())
    doc = store.get(template_id) or abort(404)
    if request.method == "POST":
        try:
            store.update(doc, request.form, current_user.username)
            audit.record("Template changed", doc["name"])
            flash("Template saved", "success")
            return redirect(url_for("admin.template", template_id=doc["_id"]))
        except TemplateError as exc:
            flash(str(exc), "error")
    tabs = {}
    for f in doc["fields"]:
        tabs.setdefault(f["tab"], []).append(f)
    names = [shape.GENERAL] + [t for t in tabs if t != shape.GENERAL]
    return render_template("template_form.html", active="templates", template=doc, names=names, tabs=tabs,
                           used=store.used_by(doc), types=lists.values(TYPE), sub_types=lists.sub_types(),
                           lists=[l["name"] for l in lists.all() if l["name"] != SUB], page_title=doc["name"])


@bp.route("/templates/<template_id>/refresh", methods=["POST"])
@role_required(SUPER_ADMIN)
def template_refresh(template_id):
    store = Templates(get_db())
    doc = store.get(template_id) or abort(404)
    url = request.form.get("url", "").strip()
    try:
        added = store.refresh(doc, url, fetch_json(url, current_app.config["EDGE"]), current_user.username)
        audit.record("Template fields refreshed", doc["name"], "%d new" % added)
        flash("%d new field%s found. New ones start unticked." % (added, "" if added == 1 else "s"), "success")
    except FetchError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.template", template_id=doc["_id"]))


@bp.route("/templates/<template_id>/delete", methods=["POST"])
@role_required(SUPER_ADMIN)
def template_delete(template_id):
    store = Templates(get_db())
    doc = store.get(template_id) or abort(404)
    try:
        store.remove(doc)
        audit.record("Template deleted", doc["name"])
        flash("%s deleted" % doc["name"], "success")
    except TemplateError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.templates"))


# ---- columns of the server list ----
@bp.route("/list-columns", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def columns():
    db = get_db()
    every = Templates(db).all()
    if request.method == "POST":
        list_columns.save(db, every, request.form, current_user.username)
        audit.record("List columns changed", "Server list")
        flash("The server list now shows the columns you chose", "success")
        return redirect(url_for("servers.index"))
    store = Templates(db)
    return render_template("list_columns.html", active="columns", core=list_columns.CORE, shown=list_columns.core_shown(db),
                           cards=[(t, store.used_by(t), list_columns.sections(t)) for t in every],
                           page_title="List columns")


# ---- dropdown lists ----
@bp.route("/lists", methods=["GET", "POST"])
@bp.route("/lists/<list_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def lists(list_id=None):
    store = Lists(get_db())
    every = store.all()
    doc = store.get(list_id) if list_id else every[0]
    if doc is None:
        abort(404)
    parent = request.values.get("parent", "")
    if request.method == "POST":
        do, value = request.form.get("do"), request.form.get("value", "")
        try:
            if do == "new_list":
                doc = store.create(request.form.get("name", ""))
                audit.record("List created", doc["name"])
            elif do == "add":
                value = store.add(doc, value, parent)
                audit.record("List value added", doc["name"], value)
                flash("%s added" % value, "success")
            elif do == "rename":
                new = store.rename(doc, value, request.form.get("new", ""), parent)
                audit.record("List value renamed", doc["name"], "%s to %s" % (value, new))
                flash("%s is now %s" % (value, new), "success")
            elif do == "remove":
                store.remove(doc, value, parent)
                audit.record("List value removed", doc["name"], value)
                flash("%s removed" % value, "success")
            else:
                abort(400)
        except ListError as exc:
            flash(str(exc), "error")
        return redirect(url_for("admin.lists", list_id=doc["_id"], parent=parent or None))
    types = store.values(TYPE)
    if doc["name"] == SUB:
        parent = parent if parent in types else (types[0] if types else "")
    values = [(v, store.used_by(doc, v["value"], v["parent"]))
              for v in store.entries(doc, parent if doc["name"] == SUB else None)]
    return render_template("lists.html", active="lists", every=every, current=doc, values=values, types=types,
                           parent=parent, is_sub=doc["name"] == SUB, page_title="Dropdown lists")


# ---- users ----
@bp.route("/users", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def users():
    repo = UserRepository(get_db())
    if request.method == "POST":
        f = request.form
        try:
            user = repo.admin_create(f.get("username", ""), f.get("display_name", ""), f.get("role", ""),
                                     f.get("password", ""), current_user.username, f.get("email", ""))
            audit.record("User added", user.username, user.role_label)
            flash("%s added. They must change the password at first sign-in." % user.username, "success")
            return redirect(url_for("admin.users"))
        except UserError as exc:
            flash(str(exc), "error")
    return render_template("users.html", active="users", users=repo.all(), roles=ROLES, values=request.form,
                           page_title="Users")


@bp.route("/users/<user_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def user(user_id):
    repo = UserRepository(get_db())
    person = repo.get(user_id) or abort(404)
    if request.method == "POST":
        f = request.form
        try:
            repo.admin_update(person, f.get("display_name", ""), f.get("role", ""), bool(f.get("active")),
                              current_user, f.get("email", ""))
            if f.get("password"):
                repo.admin_reset_password(person, f["password"])
            audit.record("User changed", person.username, "Password reset" if f.get("password") else "")
            flash("%s saved" % person.username, "success")
            return redirect(url_for("admin.users"))
        except UserError as exc:
            flash(str(exc), "error")
    return render_template("user_form.html", active="users", person=person, roles=ROLES, page_title=person.username)


@bp.route("/audit")
@role_required(SUPER_ADMIN)
def audit_trail():
    page = max(1, request.args.get("page", 1, type=int))
    rows = list(get_db().audit.find().sort("at", -1).skip((page - 1) * 50).limit(51))
    known = {s["host"]: names.label(s) for s in get_db().servers.find({}, {"host": 1, "ip": 1})}
    for r in rows:  # entries from before 0.5 hold full host names
        r["target"] = known.get(r["target"], r["target"])
    return render_template("audit.html", active="audit", rows=rows[:50], page=page, more=len(rows) > 50,
                           page_title="Audit trail")
