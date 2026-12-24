#!/usr/bin/env bash
# Installs or updates the Edge portal on this server. Run as root:
#   cd /opt/edge && sudo bash deploy/install.sh
# First run: makes the settings file, the service and the first sign-in.
# Later runs (after git pull): updates the packages and restarts. Settings are kept.
# Optional: EDGE_MONGO_URI='mongodb://user:password@host:27017/?authSource=admin'
set -euo pipefail
APP=/opt/edge CONF=/etc/edge/config.yaml PORT=6002
fail() { echo "Stopped: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run this as root."
cd "$(dirname "$0")/.."
[ "$(pwd -P)" = "$APP" ] || fail "Edge must be in $APP. This copy is in $(pwd -P)."
PY=$(command -v python3.9 || command -v python3.11 || command -v python3.12 || true)
[ -n "$PY" ] || fail "Python 3.9 is missing. Install it first: dnf install -y python39"

FIRST=no; [ -f "$CONF" ] || FIRST=yes
if [ "$FIRST" = yes ] && command -v ss >/dev/null && ss -ltn | awk '{print $4}' | grep -q ":$PORT\$"; then
  fail "port $PORT is already in use. See what uses it: ss -ltnp | grep :$PORT"
fi

echo "1/4 Python packages"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

echo "2/4 Service user and settings"
id edge >/dev/null 2>&1 || useradd --system --home-dir "$APP" --no-create-home --shell /sbin/nologin edge
if [ "$FIRST" = yes ]; then
  install -d -m 750 -g edge /etc/edge
  EDGE_MONGO_URI="${EDGE_MONGO_URI:-}" .venv/bin/python - "$CONF" <<'PY'
import json, os, re, secrets, sys
text = open("config.example.yaml", encoding="utf-8").read()
password = "Edge-" + secrets.token_urlsafe(9) + "-7"
def put(old, new):
    global text
    assert text.count(old) == 1, old
    text = text.replace(old, new)
put("secret_key: change-me", "secret_key: " + secrets.token_hex(32))
put('  token: ""', "  token: " + "t" + secrets.token_hex(24))
put('  username: admin\n  password: ""', "  username: admin\n  password: " + json.dumps(password))
if os.environ.get("EDGE_MONGO_URI"):
    put("uri: mongodb://localhost:27017", "uri: " + json.dumps(os.environ["EDGE_MONGO_URI"]))
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(text)
PY
  chown root:edge "$CONF"; chmod 640 "$CONF"
fi

echo "3/4 Database"
PASSWORD=$(EDGE_CONFIG=$CONF .venv/bin/python - <<'PY'
import sys
from pymongo import MongoClient
from edge.config import load_config
cfg = load_config()
mongo = cfg["mongo"]
try:
    db = MongoClient(mongo["uri"], serverSelectionTimeoutMS=5000)[mongo["db_name"]]
    db.command("ping")
    print("    Using database %r" % mongo["db_name"], file=sys.stderr)
    if not db.users.find_one():  # nobody can sign in yet, so show the first password at the end
        print(cfg["bootstrap_admin"]["password"])
except Exception as exc:
    sys.exit("    %s" % str(exc)[:300])
PY
) || fail "MongoDB could not be used. Correct mongo.uri in $CONF (Pulse's settings show the address), then run this again."

# The setup directory is copied to every host, so it carries the token. A NAT IP typed there is kept.
EDGE_CONFIG=$CONF .venv/bin/python - <<'PY'
import os
from edge.config import load_config
agent, path = load_config()["agent"], "setup/settings.env"
if os.path.exists(path):
    lines = open(path, encoding="utf-8").read().splitlines()
else:
    lines = ["# Settings of the Edge host script. Restart it after a change: python3 edge_agent.py restart",
             "EDGE_AGENT_TOKEN=", "EDGE_AGENT_PORT=%s" % agent["port"],
             "# This host's NAT IP, if it has one. A host cannot find it by itself.", "EDGE_AGENT_NAT_IP="]
lines = ["EDGE_AGENT_TOKEN=" + agent["token"] if l.startswith("EDGE_AGENT_TOKEN=") else l for l in lines]
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
PY

echo "4/4 Service"
# The service user must be able to read the code. .git can hold a sign-in and setup holds the token, so they stay private.
chmod go+rx "$APP"
find "$APP" -mindepth 1 -maxdepth 1 ! -name .git ! -name setup -exec chmod -R go+rX {} +
if [ -d .git ]; then chmod 700 .git; fi
command -v restorecon >/dev/null && restorecon -R "$APP" /etc/edge || true
install -m 644 deploy/edge.service /etc/systemd/system/edge.service
systemctl daemon-reload
systemctl enable edge >/dev/null 2>&1
systemctl restart edge
for _ in $(seq 20); do
  if .venv/bin/python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$PORT/healthz', timeout=2)" 2>/dev/null; then OK=yes; break; fi
  sleep 1
done
[ "${OK:-no}" = yes ] || { journalctl -u edge -n 30 --no-pager; fail "Edge did not start. The log is above."; }

echo
echo "Edge is running: http://$(hostname -f 2>/dev/null || uname -n):$PORT"
if [ -n "$PASSWORD" ]; then
  echo "First sign-in:   admin / $PASSWORD   (you choose a new password straight away)"
fi
if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1 && ! firewall-cmd -q --query-port=$PORT/tcp; then
  echo "The firewall blocks port $PORT. To open it: firewall-cmd --permanent --add-port=$PORT/tcp && firewall-cmd --reload"
fi
