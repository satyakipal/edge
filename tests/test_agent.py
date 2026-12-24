import importlib.util
import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("edge_agent", Path(__file__).parent.parent / "setup" / "edge_agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def test_reading_matches_the_sample():
    """The built-in template is made from the sample, so both must have the same fields."""
    sample = json.loads((Path(__file__).parent.parent / "edge" / "sample_reading.json").read_text())
    now = agent.reading()
    assert set(now) == set(sample)
    for part in ("host", "cpu", "memory", "agent"):
        assert set(now[part]) == set(sample[part])
    assert set(now["disks"][0]) == set(sample["disks"][0])


@pytest.mark.parametrize("args,name,xms,xmx", [
    ("java -Xms2g -Xmx8g -jar /opt/app/orders.jar --password=x", "orders.jar", 2048, 8192),
    ("java -Xmx512m -Xmx1g -Dcatalina.base=/opt/tomcat-billing -cp a.jar org.apache.catalina.startup.Bootstrap start", "tomcat-billing", None, 1024),
    ("java -cp a.jar:b.jar -XX:MaxHeapSize=1073741824 com.acme.Main", "Main", None, 1024),
    ("java -Dspring.application.name=ledger -Xms262144k app.jar", "ledger", 256, None)])
def test_java_details(args, name, xms, xmx):
    args = args.split()
    assert (agent.java_name(args), agent.heap_mb(args, "-Xms", "InitialHeapSize"),
            agent.heap_mb(args, "-Xmx", "MaxHeapSize")) == (name, xms, xmx)


def test_addresses():
    assert agent.address("0100007F:1F90") == ("127.0.0.1", 8080)
    assert agent.address("00000000000000000000000001000000:0016") == ("::1", 22)


def test_only_known_callers():
    agent.Handler.token = "sesame"
    server = agent.Server(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/edge" % server.server_port

    def ask(headers):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5).status
        except urllib.error.HTTPError as exc:
            return exc.code

    assert ask({}) == 403 and ask({"Authorization": "Bearer nope"}) == 403
    assert ask({"Authorization": "Bearer sesame"}) == 200
    agent.Handler.networks = [agent.ipaddress.ip_network("10.0.0.0/8")]
    assert ask({"Authorization": "Bearer sesame"}) == 403
    agent.Handler.networks = []
    server.shutdown()


def test_settings_file(tmp_path):
    """Copied to a host, the setup directory runs with python3 and its settings file alone."""
    import shutil
    import subprocess
    import sys

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [sys.executable, shutil.copy(agent.__file__, tmp_path)]
    refused = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    assert refused.returncode == 1 and b"EDGE_AGENT_TOKEN" in refused.stdout
    (tmp_path / "settings.env").write_text("# note\nEDGE_AGENT_TOKEN=abc\nEDGE_AGENT_PORT=%d\nEDGE_AGENT_NAT_IP=203.0.113.7\n" % port)
    process = subprocess.Popen(command, stdout=subprocess.PIPE)
    try:
        assert b"listening" in process.stdout.readline()
        ask = urllib.request.Request("http://127.0.0.1:%d/edge" % port, headers={"Authorization": "Bearer abc"})
        assert json.load(urllib.request.urlopen(ask))["host"]["nat_ip"] == "203.0.113.7"
    finally:
        process.terminate()
        process.wait()


def test_service_file():
    new = agent.unit("/usr/bin/python3", "/opt/edge-setup/edge_agent.py", "/opt/edge-setup/settings.env", 239)
    assert "Restart=always" in new and "User=edge-agent" in new
    assert "User=" not in agent.unit("/usr/bin/python3", "/opt/e.py", "/opt/s.env", 219)


def test_finds_applications_and_not_system_services(tmp_path):
    import subprocess
    import sys
    import time

    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "app.py").write_text(
        "import os, socket, time\ns = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(1)\n"
        "print(s.getsockname()[1], flush=True)\nos.fork(); time.sleep(30)\n")
    app = subprocess.Popen([sys.executable, "-u", "app.py", "--password=secret"], cwd=str(tmp_path / "shop"), stdout=subprocess.PIPE)
    other = subprocess.Popen(["sleep", "30"])
    try:
        port = app.stdout.readline().decode().strip()
        time.sleep(0.3)
        rows = agent.services(agent.applications(), agent.listeners())
        mine = [r for r in rows if r["name"] == "shop/app.py"]
        assert len(mine) == 1 and mine[0]["type"] == "Python" and mine[0]["ports"] == port  # the forked worker is not a row
        sample = json.loads((Path(__file__).parent.parent / "edge" / "sample_reading.json").read_text())
        assert set(mine[0]) == set(sample["services"][0]) and mine[0]["listens_on"] == "127.0.0.1"
        others = agent.other_services(agent.applications(), agent.listeners())
        assert "sleep" not in str(rows + others) and "secret" not in str(rows + others)
        assert "app.py" not in str(others) and others and set(others[0]) == set(rows[0])
    finally:
        subprocess.run(["pkill", "-P", str(app.pid)])
        app.kill(), other.kill()


@pytest.mark.parametrize("kind,command,name,system", [
    ("Python", "python3 /usr/sbin/firewalld --nofork", "firewalld", True),
    ("Python", "/usr/libexec/platform-python -Es /usr/sbin/tuned -l", "tuned", True),
    ("Python", "python3 -W ignore /opt/shop/main.py x", "shop/main.py", False),
    ("Python", "python3 -m http.server 80", "http.server", False),
    ("Python", "/opt/shop/.venv/bin/python /opt/shop/.venv/bin/gunicorn -w 2 wsgi:app", "work gunicorn", False),
    ("Python", "python3 /usr/bin/celery worker", "work celery", False),
    ("Node.js", "node --require /opt/x.js dist/index.js", "dist/index.js", False),
    ("Node.js", "node /usr/lib/node_modules/npm/bin/npm-cli.js start", "npm-cli.js", True),
    ("Node.js", "node /srv/orders-api.js", "orders-api.js", False)])
def test_script_names(kind, command, name, system):
    script = agent.script_of(kind, command.split())
    assert (agent.script_name(kind, script, "/srv/work"), agent.is_system(kind, script)) == (name, system)
