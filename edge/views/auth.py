"""Sign in, sign out, change password, health check."""
from datetime import timedelta
from urllib.parse import urlsplit

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..db import get_db, ping, utcnow
from ..users import UserRepository, validate_password

bp = Blueprint("auth", __name__)
MAX_FAILURES = 8  # in 15 minutes, for one user name from one address


def _safe_next(target: str) -> str:
    """Only same-site relative addresses."""
    parts = urlsplit(target or "")
    if not target or parts.scheme or parts.netloc or not target.startswith("/") or target[1:2] in ("/", "\\"):
        return url_for("servers.index")
    return target


@bp.route("/healthz")
def healthz():
    ok = ping()
    return {"status": "ok" if ok else "database unreachable"}, 200 if ok else 503


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("servers.index"))
    if request.method == "POST":
        db, name = get_db(), request.form.get("username", "").strip()
        key = "%s|%s" % (name.lower()[:80], request.remote_addr)
        failures = {"key": key, "at": {"$gt": utcnow() - timedelta(minutes=15)}}
        user = UserRepository(db).find_by_username(name)
        if db.login_failures.count_documents(failures) >= MAX_FAILURES:
            flash("Too many attempts. Wait 15 minutes, then try again.", "error")
        elif user is None or not user.check_password(request.form.get("password", "")):
            db.login_failures.insert_one({"key": key, "at": utcnow()})
            current_app.logger.info("Failed sign-in for %r from %s", name, request.remote_addr)
            flash("Incorrect username or password.", "error")
        elif not user.is_active:
            flash("This account is disabled. Contact a Super Admin.", "error")
        else:
            db.login_failures.delete_many({"key": key})
            session.permanent = True
            login_user(user)
            UserRepository(db).record_login(user)
            return redirect(url_for("auth.password") if user.must_change_password
                            else _safe_next(request.args.get("next", "")))
    return render_template("login.html", page_title="Sign in")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/password", methods=["GET", "POST"])
@login_required
def password():
    if request.method == "POST":
        old, new = request.form.get("current_password", ""), request.form.get("new_password", "")
        if not current_user.check_password(old):
            error = "Current password is incorrect."
        elif new != request.form.get("confirm_password", ""):
            error = "New passwords do not match."
        elif new == old:
            error = "Choose a password different from the current one."
        else:
            error = validate_password(new)
        if error:
            flash(error, "error")
        else:
            UserRepository(get_db()).set_password(current_user, new)
            login_user(current_user)  # the change ended every session, so start a new one here
            flash("Password updated.", "success")
            return redirect(url_for("servers.index"))
    return render_template("password.html", page_title="Change password")
