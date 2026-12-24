"""How a server is named on screens and in files: the part of its host name before the first dot."""
import ipaddress

from flask import g, has_app_context

from .db import get_db


def short(host: str) -> str:
    """app-01.dept.example.com becomes app-01. An IP address stays whole."""
    host = str(host or "")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        return host.split(".")[0] or host


def label(server: dict) -> str:
    """The short name. Servers that share one also show their IP address."""
    name = short(server["host"])
    if has_app_context() and name.lower() in shared():
        return "%s (%s)" % (name, server["ip"])
    return name


def shared() -> set:
    """Names, in small letters, that more than one server has. Only servers saved before 0.5.2 can share one."""
    if "shared_names" not in g:
        g.shared_names = {r["_id"] for r in get_db().servers.aggregate(
            [{"$group": {"_id": "$short_lower", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}}])}
    return g.shared_names
