#!/usr/bin/env python3
"""Edge host script: answers one read-only request with details about this Linux host.

It never pushes anything. Edge calls GET /edge when it needs a reading, and the script
measures the host at that moment. Standard library only, Python 3.6 or newer.

  python3 edge_agent.py install   as root: run it as the systemd service "edge-agent", always on
  python3 edge_agent.py --print   show a reading, without starting anything
  python3 edge_agent.py           run in this window; the service does this

After changing settings.env or replacing this file: systemctl restart edge-agent

Settings are read from settings.env beside this file. An environment variable of the same name wins.
  EDGE_AGENT_TOKEN   shared secret; the caller must send it as "Authorization: Bearer ..."
  EDGE_AGENT_ALLOW   comma-separated caller addresses or networks, e.g. 10.20.4.11,10.30.0.0/16
  EDGE_AGENT_BIND    address to listen on (default 0.0.0.0)
  EDGE_AGENT_PORT    port to listen on (default 9105)
  EDGE_AGENT_IP      this host's IP address, when the guess is wrong
  EDGE_AGENT_NAT_IP  this host's NAT IP; a host cannot discover it by itself

Command lines are never sent, because they can hold passwords.
"""
import hmac
import ipaddress
import json
import os
import platform
import pwd
import re
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

VERSION = "1.4"
SERVICE = "edge-agent"
FOLDER = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(FOLDER, "edge_agent.pid")
UNIT = """# Edge host script. Written by: python3 edge_agent.py install
[Unit]
Description=Edge host script (read-only host details)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
{own_user}CapabilityBoundingSet={rights}
EnvironmentFile={settings}
ExecStart={python} {script}
# Always on: started again after any stop except "systemctl stop", however often it ends.
Restart=always
RestartSec=5
StartLimitInterval=0
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=true
MemoryMax=128M
CPUQuota=25%

[Install]
WantedBy=multi-user.target
"""
GB = 1024.0 ** 3
LISTEN = "0A"
REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "nfs", "nfs4", "cifs", "vfat", "gfs2", "ocfs2"}


def read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except (OSError, IOError):
        return ""


def gb(value):
    return round(value / GB, 1)


def percent(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


# ---- host, CPU and memory ----
def main_ip():
    """The address this host uses for outgoing traffic. No packet is sent."""
    fixed = os.environ.get("EDGE_AGENT_IP", "").strip()
    if fixed:
        return fixed
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


def os_name():
    match = re.search(r'^PRETTY_NAME="?([^"\n]+)', read("/etc/os-release"), re.M)
    return match.group(1) if match else platform.system()


def host():
    seconds = int(float((read("/proc/uptime").split() or ["0"])[0]))
    return {
        "hostname": socket.gethostname(),
        "ip": main_ip(),
        "nat_ip": os.environ.get("EDGE_AGENT_NAT_IP", "").strip(),
        "os": os_name(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "uptime_days": round(seconds / 86400.0, 1),
        "timezone": time.strftime("%Z"),
    }


def cpu_times():
    fields = [int(x) for x in read("/proc/stat").split("\n")[0].split()[1:9]]
    return sum(fields), fields[3] + fields[4]  # all, idle + iowait


def cpu(sample=0.5):
    total0, idle0 = cpu_times()
    time.sleep(sample)
    total1, idle1 = cpu_times()
    span = total1 - total0
    info = read("/proc/cpuinfo")
    model = re.search(r"^model name\s*:\s*(.+)$", info, re.M)
    load = os.getloadavg()
    return {
        "cores": os.cpu_count() or 0,
        "model": model.group(1).strip() if model else platform.processor(),
        "used_percent": percent(span - (idle1 - idle0), span),
        "load_1m": round(load[0], 2),
        "load_5m": round(load[1], 2),
        "load_15m": round(load[2], 2),
    }


def memory():
    info = {}
    for line in read("/proc/meminfo").splitlines():
        name, _, rest = line.partition(":")
        if rest.split():
            info[name] = int(rest.split()[0]) * 1024
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", info.get("MemFree", 0))
    swap = info.get("SwapTotal", 0)
    swap_used = swap - info.get("SwapFree", 0)
    return {
        "total_gb": gb(total),
        "used_gb": gb(total - available),
        "available_gb": gb(available),
        "used_percent": percent(total - available, total),
        "swap_total_gb": gb(swap),
        "swap_used_gb": gb(swap_used),
    }


# ---- disks and network ----
def disks():
    out, seen = [], set()
    for line in read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] not in REAL_FS or parts[0] in seen:
            continue
        mount = parts[1].replace("\\040", " ")
        if parts[2] in ("nfs", "nfs4", "cifs"):
            # A dead network mount would hang the reading, so it is listed but not measured.
            out.append({"mount": mount, "size_gb": None, "used_gb": None, "used_percent": None,
                        "file_system": parts[2]})
            continue
        try:
            st = os.statvfs(mount)
        except OSError:
            continue
        if not st.f_blocks:
            continue
        seen.add(parts[0])
        size, used = st.f_blocks * st.f_frsize, (st.f_blocks - st.f_bfree) * st.f_frsize
        usable = used + st.f_bavail * st.f_frsize
        out.append({"mount": mount, "size_gb": gb(size), "used_gb": gb(used),
                    "used_percent": percent(used, usable), "file_system": parts[2]})
    return sorted(out, key=lambda d: d["mount"])


def interface_ip(name):
    import fcntl

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return ""
    finally:
        sock.close()


def network():
    out = []
    try:
        names = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return out
    for name in names:
        if name == "lo":
            continue
        base = "/sys/class/net/%s/" % name
        speed = read(base + "speed").strip()
        out.append({"interface": name, "address": interface_ip(name), "mac": read(base + "address").strip(),
                    "state": read(base + "operstate").strip(),
                    "speed_mbps": int(speed) if speed.isdigit() else None})
    return out


# ---- processes, services and ports ----
def address(raw):
    """'0100007F:1F90' from /proc/net/tcp as ('127.0.0.1', 8080)."""
    host_hex, port_hex = raw.split(":")
    packed = b"".join(struct.pack("=I", int(host_hex[i:i + 8], 16)) for i in range(0, len(host_hex), 8))
    family = socket.AF_INET if len(packed) == 4 else socket.AF_INET6
    return socket.inet_ntop(family, packed), int(port_hex, 16)


def listeners():
    """{socket inode: (address, port)} for every listening TCP socket."""
    out = {}
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in read(path).splitlines()[1:]:
            parts = line.split()
            if len(parts) > 9 and parts[3] == LISTEN:
                out[parts[9]] = address(parts[1])
    return out


def arguments(pid):
    return [a for a in read("/proc/%s/cmdline" % pid).split("\0") if a]


def unit_of(pid):
    """The systemd service a process belongs to, or ''."""
    found = re.findall(r"/([^/\n]+)\.service(?:/|$)", read("/proc/%s/cgroup" % pid), re.M)
    names = [n for n in found if not n.startswith("user@")]
    return names[-1].replace("\\x2d", "-") if names else ""


def java_name(args):
    """A readable name for a Java process: its app name, Tomcat folder, jar or main class."""
    props = dict(a[2:].split("=", 1) for a in args if a.startswith("-D") and "=" in a)
    for key in ("spring.application.name", "jboss.server.name", "app.name"):
        if props.get(key):
            return props[key]
    if props.get("catalina.base"):
        return os.path.basename(props["catalina.base"].rstrip("/"))
    skip = False
    for i, arg in enumerate(args[1:], 1):
        if skip:
            skip = False
        elif arg == "-jar" and i + 1 < len(args):
            return os.path.basename(args[i + 1])
        elif arg in ("-cp", "-classpath", "--class-path", "-p", "--module-path", "--add-modules", "--add-opens"):
            skip = True
        elif not arg.startswith("-") and not arg.startswith("@"):
            return arg.split("/")[-1].split(".")[-1]
    return "java"


def heap_mb(args, short, long):
    """-Xmx8g or -XX:MaxHeapSize=... in MB; the last one given wins, as in Java. None = not set."""
    size = None
    for arg in args:
        match = re.match(r"^(?:%s|-XX:%s=)(\d+)([kKmMgGtT]?)$" % (short, long), arg)
        if match:
            unit = {"": 1.0 / 1024 ** 2, "k": 1.0 / 1024, "m": 1, "g": 1024, "t": 1024 ** 2}[match.group(2).lower()]
            size = int(round(int(match.group(1)) * unit))
    return size


TOOLS = {"gunicorn", "uvicorn", "hypercorn", "daphne", "waitress-serve", "celery", "uwsgi", "flask", "streamlit"}
COMMON_FILES = {"app.py", "main.py", "run.py", "server.py", "manage.py", "wsgi.py", "__main__.py", "app.js", "main.js",
                "index.js", "server.js", "start.js"}
SYSTEM_FOLDERS = ("/usr/bin/", "/usr/sbin/", "/usr/lib/", "/usr/lib64/", "/usr/libexec/", "/usr/share/",
                  "/bin/", "/sbin/", "/lib/", "/lib64/")
WRAPPERS = {"npm", "npx", "yarn", "npm-cli.js", "npx-cli.js", "yarn.js"}
# Options that are followed by a value, so the value is not the script.
VALUE_OPTIONS = {"Python": {"-W", "-X", "--check-hash-based-pycs"},
                 "Node.js": {"-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions"}}


def kind_of(pid, comm, args):
    """Java, Python, Node.js, Nginx or Geth. Everything else is a system service and gives ''."""
    try:
        program = os.path.basename(os.readlink("/proc/%s/exe" % pid).replace(" (deleted)", ""))
    except OSError:
        program = ""  # not allowed to look
    for name in (program, comm, os.path.basename(args[0]) if args else ""):
        if name in ("java", "jsvc"):
            return "Java"
        if re.match(r"^(python[\d.]*|pypy[\d.]*|uwsgi|platform-python[\d.]*)$", name):
            return "Python"
        if name in ("node", "nodejs"):
            return "Node.js"
        if name in ("nginx", "openresty"):
            return "Nginx"
        if name == "geth":
            return "Geth"
    return ""


def script_of(kind, args):
    """The script, module or tool that Python or Node.js runs, or ''."""
    skip = False
    for i, arg in enumerate(args[1:], 1):
        if skip:
            skip = False
        elif kind == "Python" and arg == "-m":
            return args[i + 1] if i + 1 < len(args) else ""
        elif arg in ("-c", "-e", "--eval", "-p", "--print"):
            return ""
        elif arg in VALUE_OPTIONS[kind]:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return ""


def script_name(kind, script, folder):
    """A readable name: orders.py, shop/app.py for a common file name, or shop gunicorn for a tool."""
    base = os.path.basename(script.rstrip("/"))
    if base in TOOLS:
        return ("%s %s" % (os.path.basename(folder), base)).strip()
    if base in COMMON_FILES:
        parent = os.path.basename(os.path.dirname(os.path.normpath(os.path.join(folder or "/", script))))
        return "%s/%s" % (parent, base) if parent else base
    return base


def is_system(kind, script):
    """Python and Node.js programs that belong to the operating system, such as firewalld or tuned."""
    if os.path.basename(script) in TOOLS:
        return False
    return script.startswith(SYSTEM_FOLDERS) or "/.ansible/" in script or os.path.basename(script) in WRAPPERS


def shared_memory_mb(pids):
    """Memory of a program that runs as several processes. What they share is counted once, where Linux tells."""
    total = 0
    for pid in pids:
        rollup = read("/proc/%s/smaps_rollup" % pid)
        found = re.search(r"^Pss:\s+(\d+)", rollup, re.M) or re.search(
            r"^VmRSS:\s+(\d+)", read("/proc/%s/status" % pid), re.M)
        total += int(found.group(1)) if found else 0
    return total // 1024


def user_of(status):
    """The user a process runs as, from its /proc status."""
    uid = re.search(r"^Uid:\s+(\d+)", status, re.M)
    try:
        return pwd.getpwuid(int(uid.group(1))).pw_name
    except (KeyError, AttributeError):
        return uid.group(1) if uid else ""


def open_ports(pids, sockets):
    """(ports, addresses) these processes listen on."""
    ports, addresses = set(), set()
    for pid in pids:
        for inode in socket_inodes(pid):
            if inode in sockets:
                addresses.add(sockets[inode][0])
                ports.add(sockets[inode][1])
    return ports, addresses


def applications():
    """{pid: details} of every Java, Python, Node.js, Nginx and Geth process, except this script."""
    out = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) == os.getpid():
            continue
        comm, status = read("/proc/%s/comm" % pid).strip(), read("/proc/%s/status" % pid)
        rss = re.search(r"^VmRSS:\s+(\d+)", status, re.M)
        if not comm or not rss:
            continue  # ended while we were looking, or a kernel thread
        args = arguments(pid)
        kind = kind_of(pid, comm, args)
        if not kind:
            continue
        parent = re.search(r"^PPid:\s+(\d+)", status, re.M)
        user = user_of(status)
        main = bool(parent) and parent.group(1) == "1"  # started by systemd itself
        name = script = ""
        if kind == "Java":
            name = java_name(args)
        elif kind in ("Python", "Node.js"):
            try:
                folder = os.readlink("/proc/%s/cwd" % pid)
            except OSError:
                folder = ""
            script = script_of(kind, args)
            if is_system(kind, script) or os.path.basename(script) == os.path.basename(__file__):
                continue
            name = script_name(kind, script, folder) if script else ""
        else:
            name = kind.lower()
        if kind != "Java" and kind != "Nginx" and main and unit_of(pid):
            name = unit_of(pid)
        out[pid] = {"name": name, "kind": kind, "user": user, "parent": parent.group(1) if parent else "",
                    "args": args, "rss_kb": int(rss.group(1)), "script": script}
    return out


def services(apps, sockets):
    """One row for each Java, Python, Node.js, Nginx and Geth program. Worker processes count with their parent."""

    def owner(pid):
        """The process that started this worker, when both belong to one program."""
        seen = set()
        while pid not in seen:
            seen.add(pid)
            mine, above = apps[pid], apps.get(apps[pid]["parent"])
            if mine["kind"] == "Java" or not above or above["kind"] != mine["kind"]:
                break
            if mine["name"] and mine["script"] != above["script"]:
                break
            pid = mine["parent"]
        return pid

    groups = {}
    for pid in apps:
        groups.setdefault(owner(pid), []).append(pid)
    rows = []
    for main, pids in groups.items():
        app = apps[main]
        ports, addresses = open_ports(pids, sockets)
        if not app["name"] and not ports:
            continue  # someone's Python or Node.js prompt
        java = app["kind"] == "Java"
        rows.append({"name": app["name"] or app["kind"], "type": app["kind"], "ports": ", ".join(map(str, sorted(ports))),
                     "xms_mb": heap_mb(app["args"], "-Xms", "InitialHeapSize") if java else None,
                     "xmx_mb": heap_mb(app["args"], "-Xmx", "MaxHeapSize") if java else None,
                     "memory_used_mb": app["rss_kb"] // 1024 if len(pids) == 1 else shared_memory_mb(pids),
                     "user": app["user"], "listens_on": ", ".join(sorted(addresses)), "pid": int(main)})
    order = {"Java": 0, "Python": 1, "Node.js": 2, "Nginx": 3, "Geth": 4}
    return sorted(rows, key=lambda r: (order[r["type"]], r["name"].lower(), r["pid"]))


def other_services(apps, sockets):
    """Everything else that runs as a systemd service or listens on a port, with the same details."""
    app_units = {unit_of(pid) for pid in apps}
    groups = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        comm, status = read("/proc/%s/comm" % pid).strip(), read("/proc/%s/status" % pid)
        if pid in apps or not comm or "VmRSS:" not in status:
            continue
        unit = unit_of(pid)
        if unit and unit in app_units:
            continue  # a helper of a service that is already listed
        ports, addresses = open_ports([pid], sockets)
        if not unit and not ports:
            continue
        found = groups.setdefault(unit or comm, {"pids": [], "ports": set(), "addresses": set(), "user": ""})
        found["pids"].append(pid)
        found["ports"] |= ports
        found["addresses"] |= addresses
        if not found["user"] or re.search(r"^PPid:\s+1$", status, re.M):
            found["user"] = user_of(status)
    return [{"name": name, "type": "Other", "ports": ", ".join(map(str, sorted(g["ports"]))), "xms_mb": None,
             "xmx_mb": None, "memory_used_mb": shared_memory_mb(g["pids"]), "user": g["user"],
             "listens_on": ", ".join(sorted(g["addresses"])), "pid": min(map(int, g["pids"]))}
            for name, g in sorted(groups.items(), key=lambda item: item[0].lower())]


def socket_inodes(pid):
    out = set()
    try:
        for fd in os.listdir("/proc/%s/fd" % pid):
            try:
                link = os.readlink("/proc/%s/fd/%s" % (pid, fd))
            except OSError:
                continue
            if link.startswith("socket:["):
                out.add(link[8:-1])
    except OSError:
        pass  # not allowed to look, or the process ended
    return out


def reading():
    apps, sockets = applications(), listeners()
    return {
        "agent": {"version": VERSION, "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "host": host(), "cpu": cpu(), "memory": memory(), "disks": disks(), "network": network(),
        "services": services(apps, sockets), "other_services": other_services(apps, sockets),
    }


# ---- web server ----
def allowed_networks():
    raw = os.environ.get("EDGE_AGENT_ALLOW", "")
    return [ipaddress.ip_network(p.strip(), strict=False) for p in raw.split(",") if p.strip()]


class Handler(BaseHTTPRequestHandler):
    server_version = "EdgeAgent/" + VERSION
    sys_version = ""
    timeout = 15
    token = ""
    networks = []

    def permitted(self):
        caller = ipaddress.ip_address(self.client_address[0])
        if self.networks and not any(caller in net for net in self.networks):
            return False
        if self.token:
            sent = self.headers.get("Authorization", "")
            return hmac.compare_digest(sent.encode("utf-8", "replace"), ("Bearer " + self.token).encode("utf-8"))
        return True

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == "/healthz":
            return self.answer(200, {"status": "ok"})
        if path != "/edge":
            return self.answer(404, {"error": "Not found. Use /edge"})
        if not self.permitted():
            return self.answer(403, {"error": "Not allowed. Check the token and the allowed addresses."})
        try:
            return self.answer(200, reading())
        except Exception as exc:  # keep serving, and say what went wrong in the log
            self.log_error("reading failed: %r", exc)
            return self.answer(500, {"error": "The host could not be read. See the log of the host script."})

    def answer(self, code, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


# ---- settings, start and stop ----
def load_settings(path):
    for line in read(path).splitlines():
        name, eq, value = line.strip().partition("=")
        if eq and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("'\""))


def port():
    return int(os.environ.get("EDGE_AGENT_PORT") or 9105)


def stop_background_copy():
    """Version 1.1 could run without a service. Such a copy would still hold the port."""
    pid = read(PID_FILE).strip()
    if pid.isdigit() and os.path.abspath(__file__) in arguments(pid):
        os.kill(int(pid), signal.SIGTERM)
        time.sleep(1)
    for path in (PID_FILE, os.path.join(FOLDER, "edge_agent.log")):
        if os.path.exists(path):
            os.remove(path)


def answers():
    bind = os.environ.get("EDGE_AGENT_BIND") or "0.0.0.0"
    url = "http://%s:%d/healthz" % ("127.0.0.1" if bind == "0.0.0.0" else bind, port())
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(url, timeout=2).status == 200
    except (OSError, ValueError):
        return False


def unit(python, script, settings, systemd):
    """The service file. It runs as its own user where systemd can give that user the two rights it needs."""
    rights = "CAP_SYS_PTRACE CAP_DAC_READ_SEARCH"  # to see which process owns a port
    own_user = "User=%s\nGroup=%s\nAmbientCapabilities=%s\n" % (SERVICE, SERVICE, rights) if systemd >= 229 else ""
    return UNIT.format(python=python, script=script, settings=settings, own_user=own_user, rights=rights)


def install():
    if os.geteuid() != 0:
        sys.exit("Run this as root.")
    script, settings = os.path.abspath(__file__), os.path.join(FOLDER, "settings.env")
    if re.search(r"\s", script) or FOLDER.startswith(("/root", "/home", "/tmp")):
        sys.exit("Move this directory to /opt/edge-setup first, then run this again from there.")
    check_settings()
    try:
        systemd = int(re.search(r"\d+", subprocess.check_output(["systemctl", "--version"]).decode()).group())
    except (OSError, subprocess.CalledProcessError, AttributeError):
        sys.exit("This host has no systemctl.")
    stop_background_copy()
    try:
        pwd.getpwnam(SERVICE)
    except KeyError:
        subprocess.check_call(["useradd", "--system", "--no-create-home", "--shell", "/sbin/nologin", SERVICE])
    os.chmod(FOLDER, 0o755)
    os.chmod(script, 0o644)
    os.chmod(settings, 0o600)
    path = "/etc/systemd/system/%s.service" % SERVICE
    with open(path, "w") as fh:
        fh.write(unit(sys.executable, script, settings, systemd))
    os.chmod(path, 0o644)
    if os.path.exists("/usr/sbin/restorecon"):
        subprocess.call(["/usr/sbin/restorecon", "-R", FOLDER, path])
    for command in (["daemon-reload"], ["enable", "--quiet", SERVICE], ["restart", SERVICE]):
        subprocess.check_call(["systemctl"] + command)
    for _ in range(20):
        time.sleep(0.5)
        if answers() and subprocess.call(["systemctl", "is-active", "--quiet", SERVICE]) == 0:
            break
    else:
        subprocess.call(["journalctl", "-u", SERVICE, "-n", "15", "--no-pager"])
        sys.exit("The service does not answer. Its log is above.")
    print("The service %s is active, and starts by itself at boot." % SERVICE)
    print("Enter this address in Edge: http://%s:%d/edge" % (main_ip() or socket.gethostname(), port()))


def check_settings():
    if not os.environ.get("EDGE_AGENT_TOKEN") and not allowed_networks():
        sys.exit("Set EDGE_AGENT_TOKEN in settings.env first, so that not everyone can read this host.")


def main():
    load_settings(os.path.join(FOLDER, "settings.env"))
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "--print":
        print(json.dumps(reading(), indent=2))
    elif command == "install":
        install()
    elif command:
        sys.exit("Use: python3 edge_agent.py install. Then: systemctl status edge-agent")
    else:
        serve()


def serve():
    Handler.token = os.environ.get("EDGE_AGENT_TOKEN", "").strip()
    Handler.networks = allowed_networks()
    check_settings()
    bind = (os.environ.get("EDGE_AGENT_BIND") or "0.0.0.0", port())
    server = Server(bind, Handler)
    print("edge-agent %s listening on %s:%d" % ((VERSION,) + bind), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
