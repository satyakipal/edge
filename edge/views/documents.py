"""Documents of servers, the Artifacts page, and the search box at the top."""
from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from .. import audit, names, search
from ..db import get_db
from ..documents import DocumentError, Documents, can_delete
from ..rbac import EDITOR, is_super_admin, role_required
from ..servers import Servers

bp = Blueprint("documents", __name__)
PAGE = 50


@bp.route("/artifacts")
@login_required
def index():
    q, page = request.args.get("q", "").strip()[:200], max(1, request.args.get("page", 1, type=int))
    docs = Documents(get_db()).find(search.words(q), (page - 1) * PAGE, PAGE + 1)
    return render_template("artifacts.html", active="artifacts", page_title="All documents", docs=docs[:PAGE], q=q, page=page,
                           more=len(docs) > PAGE)


@bp.route("/search")
@login_required
def find():
    q = request.args.get("q", "").strip()[:200]
    return render_template("search.html", active="search", page_title="Results for “%s”" % q if q else "Everything", q=q,
                           groups=search.run(get_db(), q, is_super_admin(current_user)))


def _tab(server_id):
    return redirect(url_for("servers.view", server_id=server_id, _anchor="tab-documents"))


@bp.route("/servers/<server_id>/documents", methods=["POST"])
@role_required(EDITOR)
def upload(server_id):
    server = Servers(get_db()).get(server_id) or abort(404)
    try:
        doc = Documents(get_db()).add(server, request.form.get("name"), request.files.get("file"), current_user)
        audit.record("Document added", names.label(server), doc["name"])
        flash("%s added" % doc["name"], "success")
    except DocumentError as exc:
        flash(str(exc), "error")
    return _tab(server["_id"])


@bp.route("/documents/<document_id>")
@login_required
def download(document_id):
    doc = Documents(get_db()).get(document_id) or abort(404)
    name = doc["name"] if doc["name_lower"].endswith("." + doc["ext"]) else "%s.%s" % (doc["name"], doc["ext"])
    # Always saved, never opened inside Edge, whatever the file holds.
    return send_file(Documents(get_db()).open(doc), mimetype="application/octet-stream", as_attachment=True,
                     download_name=name.replace("/", "-"))


@bp.route("/documents/<document_id>/delete", methods=["POST"])
@role_required(EDITOR)
def delete(document_id):
    doc = Documents(get_db()).get(document_id) or abort(404)
    if not can_delete(current_user, doc):
        abort(403)
    server = Servers(get_db()).get(doc["server_id"])
    Documents(get_db()).remove(doc)
    audit.record("Document deleted", names.label(server) if server else "", doc["name"])
    flash("%s deleted" % doc["name"], "success")
    return redirect(url_for("documents.index")) if request.form.get("back") == "artifacts" else _tab(doc["server_id"])
