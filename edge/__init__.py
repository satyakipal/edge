"""Edge: server infrastructure tracking portal."""
import logging
import os
import secrets
from datetime import timedelta
from typing import Any, Dict, Optional

from flask import Flask, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from pymongo.errors import DuplicateKeyError

from . import documents, names, shape, timefmt, upgrade
from .config import load_config
from .db import get_db, init_db
from .lists import Lists
from .rbac import ROLE_LABELS, can_edit, is_super_admin
from .templates_store import Templates
from .users import UserRepository, seed_bootstrap_admin

__version__ = "0.6.0"

login_manager = LoginManager()
csrf = CSRFProtect()


def create_app(config_path: Optional[str] = None, overrides: Optional[Dict[str, Any]] = None) -> Flask:
    cfg = load_config(config_path, overrides=overrides)
    logging.basicConfig(level=getattr(logging, str(cfg["logging"]["level"]).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    app = Flask(__name__)
    app.config["EDGE"] = cfg
    timefmt.configure(cfg["app"]["timezone"], cfg["app"]["timezone_label"])
    secret = cfg["app"].get("secret_key")
    if not secret or secret == "change-me":
        app.logger.warning("app.secret_key is not set; using a random key. Sessions end whenever Edge restarts.")
        secret = secrets.token_hex(32)
    app.config.update(
        SECRET_KEY=secret, SESSION_COOKIE_NAME="edge_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=bool(cfg["app"]["session_cookie_secure"]),
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=int(cfg["app"]["session_lifetime_minutes"])),
        MAX_CONTENT_LENGTH=8 * 1024 * 1024, MAX_FORM_MEMORY_SIZE=8 * 1024 * 1024, WTF_CSRF_TIME_LIMIT=None)

    init_db(app)

    @app.before_request  # before the CSRF check, because that already reads the form
    def upload_limit():
        if request.endpoint == "documents.upload":
            request.max_content_length = (documents.MAX_MB + 1) * 1024 * 1024

    csrf.init_app(app)
    _init_login(app)

    from .views import admin, auth, documents as document_views, domains, servers

    for bp in (auth.bp, servers.bp, domains.bp, document_views.bp, admin.bp):
        app.register_blueprint(bp)
    _hooks(app)
    _errors(app)
    with app.app_context():
        for step in (Lists(get_db()).seed, Templates(get_db()).seed,
                     lambda: upgrade.run(get_db()),
                     lambda: seed_bootstrap_admin(get_db(), cfg["bootstrap_admin"])):
            _first_start(step)
    return app


def _first_start(step) -> None:
    """Every Gunicorn worker runs these, so another one may create the same record first."""
    for attempt in range(5):
        try:
            step()
            return
        except DuplicateKeyError:
            if attempt == 4:
                raise


def _init_login(app: Flask) -> None:
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def load_user(session_id):
        user = UserRepository(get_db()).load_for_session(session_id)
        return user if user and user.is_active else None


def _hooks(app: Flask) -> None:
    @app.before_request
    def force_password_change():
        open_to_all = {"auth.password", "auth.logout", "static", "auth.healthz"}
        if (current_user.is_authenticated and current_user.must_change_password
                and request.endpoint not in open_to_all):
            return redirect(url_for("auth.password"))
        return None

    @app.after_request
    def headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                                    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.url_defaults
    def static_version(endpoint, values):
        """Static files carry ?v=<file time>, so browsers fetch new CSS and JS after an update."""
        if endpoint == "static" and "filename" in values:
            try:
                values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
            except OSError:
                pass

    @app.context_processor
    def inject():
        return {"app_name": app.config["EDGE"]["app"]["name"], "app_version": __version__,
                "can_edit": can_edit(current_user), "is_super_admin": is_super_admin(current_user),
                "role_labels": ROLE_LABELS, "max_mb": documents.MAX_MB, "heap_note": shape.HEAP_NOTE, "file_types": sorted(documents.KINDS),
                "can_delete_document": lambda doc: documents.can_delete(current_user, doc)}

    app.jinja_env.filters.update(when=timefmt.fmt, size=documents.size_text, label=names.label)
    app.jinja_env.globals["initials"] = lambda name: "".join(w[0] for w in (name or "?").split()[:2]).upper()


def _errors(app: Flask) -> None:
    def page(code, title, message):
        return render_template("error.html", code=code, page_title=title, message=message), code

    app.register_error_handler(403, lambda e: page(403, "Access denied", "Your role does not allow this."))
    app.register_error_handler(404, lambda e: page(404, "Page not found", "This page does not exist, or was removed."))
    app.register_error_handler(413, lambda e: page(413, "Too large", "That is too large to save. Files can be up to %d MB." % documents.MAX_MB))
    app.register_error_handler(CSRFError, lambda e: page(400, "Session expired", "Go back, refresh the page and try again."))
    app.register_error_handler(500, lambda e: page(500, "Something went wrong", "The error is in the Edge log."))
