"""Who did what, and when. Shown to Super Admins under Administration > Audit trail."""
from flask_login import current_user

from .db import get_db, utcnow


def record(action: str, target: str, detail: str = "") -> None:
    get_db().audit.insert_one({
        "at": utcnow(), "action": action, "target": target, "detail": detail[:2000],
        "user": current_user.username if current_user and current_user.is_authenticated else "system"})
