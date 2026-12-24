"""Domain Hub: overview, one environment, one domain, and the certificate checks."""
import io

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from .. import audit, exports, search, timefmt
from ..db import get_db
from ..domains import AMBER, DIRECTIONS, RED, DomainError, Domains, address, from_form, timeline
from ..lists import ENV, Lists
from ..names import short
from ..rbac import EDITOR, SUPER_ADMIN, role_required

bp = Blueprint("domains", __name__, url_prefix="/domains")


def _environments(used=()) -> list:
    """The Environment list, Production first."""
    names = set(Lists(get_db()).values(ENV)) | set(used)
    return sorted(names, key=lambda n: (n.lower() not in ("production", "prod"), n.casefold()))


def _ca_file() -> str:
    return current_app.config["EDGE"]["agent"].get("ca_file") or ""


def _domain(domain_id) -> dict:
    return Domains(get_db()).get(domain_id) or abort(404)


@bp.route("")
@login_required
def index():
    q, every = request.args.get("q", "").strip()[:200], Domains(get_db()).find()
    rows = Domains(get_db()).find(search.words(q)) if q else every
    return render_template("domains.html", active="domains", page_title="Overview", rows=rows, q=q, total=len(every),
                           line=timeline(rows, _environments(d["environment"] for d in rows)), expired=[d for d in rows if d["expiry"]["gone"]],
                           missing=[d for d in rows if d["expiry"]["days"] is None], red=RED, amber=AMBER)


@bp.route("/environment")
@login_required
def environment():
    env, q = request.args.get("env", ""), request.args.get("q", "").strip()[:200]
    if not env:
        return redirect(url_for("domains.index"))
    every = Domains(get_db()).find(environment=env)
    if not every and env not in _environments():
        abort(404)
    rows = Domains(get_db()).find(search.words(q), env) if q else every
    return render_template("domain_environment.html", active="domains", page_title=env, env=env, rows=rows, q=q, total=len(every))


@bp.route("/export.xlsx")
@login_required
def export():
    """The domains that the page shows, as an Excel file."""
    env, q = request.args.get("env", ""), request.args.get("q", "").strip()[:200]
    rows = Domains(get_db()).find(search.words(q), env)
    name = "edge-domains%s-%s.xlsx" % ("-" + exports.safe(env) if env else "", timefmt.now_local().strftime("%Y-%m-%d"))
    audit.record("Domains exported", "%d domains" % len(rows), ", ".join(filter(None, (env, q))))
    return send_file(io.BytesIO(exports.domain_list(rows)), mimetype=exports.TYPES["xlsx"][1], as_attachment=True, download_name=name)


# ---- one domain ----
def _form(mode, doc, **extra):
    hosts = sorted({short(s["host"]) for s in get_db().servers.find({}, {"host": 1})})
    return render_template("domain_form.html", active="domain_add" if mode == "new" else "domains", mode=mode, domain=doc,
                           environments=_environments(), directions=DIRECTIONS, hosts=hosts,
                           page_title="Add domain" if mode == "new" else doc["address"], **extra)


def _refused(mode, doc):
    """The form again, with what the person typed."""
    form = request.form
    typed = {k: form.get(k, "") for k in ("name", "environment", "note", "lb_vip", "lb_nat_ip", "lb_ports", "ports", "typed")}
    numbers = lambda prefix: sorted({int(k.split(".")[1]) for k in form if k.startswith(prefix) and k.split(".")[1].isdecimal()})
    typed["public_ips"] = [{k: form.get("public.%d.%s" % (n, k), "") for k in ("ip", "direction")} for n in numbers("public.")]
    typed["servers"] = [{k: form.get("server.%d.%s" % (n, k), "") for k in ("host", "ip")} for n in numbers("server.")]
    typed.update(shown_name=typed["name"], check=form.get("check") != "0", version=form.get("version", ""))
    return _form(mode, dict(doc or {}, **typed))


def _save_check(doc) -> None:
    """Reads the certificate right after saving, so that the page shows it."""
    if not doc["check"]:
        return
    problem = Domains(get_db()).check(doc, _ca_file())
    if problem:
        flash(problem + (" The typed expiry date is used." if doc["typed"] else " Type its expiry date with Edit domain."), "info")


@bp.route("/add", methods=["GET", "POST"])
@role_required(EDITOR)
def add():
    if request.method == "POST":
        try:
            doc = Domains(get_db()).create(from_form(request.form, _environments()), current_user.username)
        except DomainError as exc:
            flash(str(exc), "error")
            return _refused("new", None)
        audit.record("Domain added", address(doc), doc["environment"])
        flash("%s saved" % address(doc), "success")
        _save_check(doc)
        return redirect(url_for("domains.view", domain_id=doc["_id"]))
    env = request.args.get("env", "")
    return _form("new", {"environment": env, "check": True, "public_ips": [{}], "servers": [{}], "lb_ports": "443"})


@bp.route("/<domain_id>")
@login_required
def view(domain_id):
    doc = _domain(domain_id)
    return render_template("domain.html", active="domains", page_title=doc["address"], d=doc)


@bp.route("/<domain_id>/edit", methods=["GET", "POST"])
@role_required(EDITOR)
def edit(domain_id):
    doc = _domain(domain_id)
    if request.method == "POST":
        try:
            values = from_form(request.form, _environments([doc["environment"]]))
            saved = Domains(get_db()).update(doc, values, request.form.get("version", type=int), current_user.username)
        except DomainError as exc:
            flash(str(exc), "error")
            return _refused("edit", doc)
        changed = [k.replace("_", " ") for k in values if values[k] != doc.get(k)]
        if changed:
            audit.record("Domain changed", address(saved), ", ".join(changed))
        flash("%s saved" % address(saved), "success")
        if saved["name"] != doc["name"] or saved["port"] != doc["port"] or (saved["check"] and not doc["check"]):
            _save_check(saved)
        return redirect(url_for("domains.view", domain_id=doc["_id"]))
    return _form("edit", dict(doc, shown_name="https://" + doc["address"]))


@bp.route("/<domain_id>/delete", methods=["POST"])
@role_required(SUPER_ADMIN)
def delete(domain_id):
    doc = _domain(domain_id)
    Domains(get_db()).remove(doc)
    audit.record("Domain deleted", doc["address"], doc["environment"])
    flash("%s deleted" % doc["address"], "success")
    return redirect(url_for("domains.environment", env=doc["environment"]))


@bp.route("/<domain_id>/check", methods=["POST"])
@role_required(EDITOR)
def check(domain_id):
    doc = _domain(domain_id)
    if not doc["check"]:
        abort(404)
    problem = Domains(get_db()).check(doc, _ca_file())
    audit.record("Certificate checked", doc["address"], problem)
    flash(problem or "The certificate was read just now.", "error" if problem else "success")
    return redirect(url_for("domains.view", domain_id=doc["_id"]))


@bp.route("/check", methods=["POST"])
@role_required(EDITOR)
def check_all():
    env = request.form.get("env", "")
    results = Domains(get_db()).check_all(Domains(get_db()).find(environment=env), _ca_file())
    failed = sum(1 for r in results if r)
    audit.record("Certificates checked", env or "All environments", "%d read, %d not reached" % (len(results) - failed, failed))
    text = "%d certificate%s read." % (len(results) - failed, "" if len(results) - failed == 1 else "s")
    flash(text + (" %d could not be read." % failed if failed else ""), "info" if failed else "success")
    return redirect(url_for("domains.environment", env=env) if env else url_for("domains.index"))
