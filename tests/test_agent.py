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
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        now = agent.reading()
    assert set(now) == set(sample)
    for part in ("host", "cpu", "memory", "agent"):
        assert set(now[part]) == set(sample[part])
    mine = next(s for s in now["services"] if s["port"] == port)
    assert set(mine) == set(sample["services"][0]) and mine["listens_on"] == "127.0.0.1"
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
