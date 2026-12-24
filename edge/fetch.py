"""Asks an address for its JSON. Edge only calls out when someone asks for a reading."""
import http.client
import ipaddress
import json
import socket
import ssl
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from . import upgrade

MAX_BYTES = 3 * 1024 * 1024


class FetchError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_url(url: str) -> str:
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FetchError("Enter a full address, such as http://10.20.4.17:9105/edge")
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in url) or len(url) > 500:
        raise FetchError("Enter a full address, such as http://10.20.4.17:9105/edge")
    if parts.username or parts.password:
        raise FetchError("Leave user names and passwords out of the address, because everyone who can see the "
                         "server would see them.")
    try:
        found = {info[4][0] for info in socket.getaddrinfo(parts.hostname, port or 80, proto=socket.IPPROTO_TCP)}
    except OSError:
        raise FetchError("The name %s was not found from the Edge server." % parts.hostname)
    if any(ipaddress.ip_address(ip.split("%")[0]).is_link_local for ip in found):
        raise FetchError("That address is not a server Edge can read.")
    return url


def fetch_json(url: str, cfg: dict) -> Any:
    """The JSON that `url` returns. Raises FetchError with a message for the person."""
    agent = cfg["agent"]
    url = check_url(url)
    parts = urlsplit(url)
    headers = {"Accept": "application/json", "User-Agent": "Edge"}
    if agent.get("token") and parts.port == int(agent["port"]) and parts.path.rstrip("/") == "/edge":
        headers["Authorization"] = "Bearer " + agent["token"]
    where = "%s:%s" % (parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    context = ssl.create_default_context(cafile=agent.get("ca_file") or None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect,
                                         urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=int(agent["timeout_seconds"])) as res:
            raw = res.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise FetchError("%s refused the request. Check that agent.token in the Edge configuration matches "
                             "EDGE_AGENT_TOKEN on that host." % where)
        raise FetchError("%s answered with error %d." % (where, exc.code))
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLError):
            raise FetchError("The certificate of %s could not be trusted. Set agent.ca_file for a company "
                             "certificate." % where)
        raise FetchError("Edge could not reach %s. Check that the host script is running there and that the "
                         "firewall allows it." % where)
    except (OSError, http.client.HTTPException):
        raise FetchError("%s did not answer in time." % where)
    if len(raw) > MAX_BYTES:
        raise FetchError("The answer from %s is too large." % where)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise FetchError("%s did not answer with JSON." % where)
    if isinstance(data, list):
        data = {"items": data}
    if not isinstance(data, dict) or not data:
        raise FetchError("The answer from %s has no fields to show." % where)
    return upgrade.reading(data)
