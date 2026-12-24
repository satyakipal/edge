#!/usr/bin/env python3
"""Edge host script: answers one read-only request with details about this Linux host.

It never pushes anything. Edge calls GET /edge when it needs a reading, and the script
measures the host at that moment. Standard library only, Python 3.6 or newer.

  python3 edge_agent.py start     start it in the background; it keeps running after you log out
  python3 edge_agent.py stop      stop it
  python3 edge_agent.py restart   after changing settings.env or replacing this file
  python3 edge_agent.py status    say whether it runs
  python3 edge_agent.py --print   show a reading, without starting anything
  python3 edge_agent.py           run in this window, e.g. under systemd

Start it as root. Another user can only see their own services.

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

VERSION = "1.1"
FOLDER = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(FOLDER, "edge_agent.pid")
LOG_FILE = os.path.join(FOLDER, "edge_agent.log")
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


def processes():
    """(services with their ports, Java services)."""
    sockets = listeners()
    services, java = {}, []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        comm = read("/proc/%s/comm" % pid).strip()
        if not comm:
            continue  # the process ended while we were looking
        status = read("/proc/%s/status" % pid)
        rss = re.search(r"^VmRSS:\s+(\d+)", status, re.M)
        if not rss:
            continue  # kernel thread
        uid = re.search(r"^Uid:\s+(\d+)", status, re.M)
        try:
            user = pwd.getpwuid(int(uid.group(1))).pw_name
        except (KeyError, AttributeError):
            user = uid.group(1) if uid else ""
        open_ports = {}
        try:
            for fd in os.listdir("/proc/%s/fd" % pid):
                try:
                    link = os.readlink("/proc/%s/fd/%s" % (pid, fd))
                except OSError:
                    continue
                inode = link[8:-1] if link.startswith("socket:[") else ""
                if inode in sockets:
                    addr, port = sockets[inode]
                    open_ports.setdefault(port, set()).add(addr)
        except OSError:
            pass  # not allowed to look, or the process ended
        unit = unit_of(pid)
        args = arguments(pid) if comm == "java" or comm.startswith("java") else []
        name = java_name(args) if args else unit or comm
        for port, addrs in open_ports.items():
            row = services.setdefault((name, port), {"name": name, "port": port, "listens_on": set(),
                                                     "status": "Running", "user": user, "unit": unit})
            row["listens_on"] |= addrs
        if unit and not open_ports:
            services.setdefault((name, None), {"name": name, "port": None, "listens_on": set(),
                                               "status": "Running", "user": user, "unit": unit})
        if args:
            java.append({"name": name, "xms_mb": heap_mb(args, "-Xms", "InitialHeapSize"),
                         "xmx_mb": heap_mb(args, "-Xmx", "MaxHeapSize"),
                         "memory_used_mb": int(rss.group(1)) // 1024, "user": user,
                         "ports": ", ".join(str(p) for p in sorted(open_ports)), "pid": int(pid)})
    with_port = {name for name, port in services if port is not None}
    rows = [dict(r, listens_on=", ".join(sorted(r["listens_on"]))) for (name, port), r in services.items()
            if port is not None or name not in with_port]
    rows.sort(key=lambda r: (r["port"] is None, r["name"].lower(), r["port"] or 0))
    return rows, sorted(java, key=lambda r: (r["name"].lower(), r["pid"]))


def reading():
    services, java = processes()
    return {
        "agent": {"version": VERSION, "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "host": host(), "cpu": cpu(), "memory": memory(), "disks": disks(), "network": network(),
        "services": services, "java": java,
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


def running():
    """The process started earlier from this folder, or 0."""
    pid = read(PID_FILE).strip()
    return int(pid) if pid.isdigit() and os.path.abspath(__file__) in arguments(pid) else 0


def answers():
    local = os.environ.get("EDGE_AGENT_BIND") or "127.0.0.1"
    url = "http://%s:%d/healthz" % ("127.0.0.1" if local == "0.0.0.0" else local, port())
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(url, timeout=2).status == 200
    except (OSError, ValueError):
        return False


def start():
    if running():
        print("Already running (process %d)." % running())
    else:
        with open(LOG_FILE, "w") as log:
            process = subprocess.Popen([sys.executable, os.path.abspath(__file__)], cwd="/", start_new_session=True,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        for _ in range(20):
            time.sleep(0.25)
            if process.poll() is not None:
                sys.exit("It did not start:\n" + (read(LOG_FILE).strip().splitlines() or ["no reason given"])[-1])
            if answers():
                break
        else:
            process.terminate()
            sys.exit("It started but does not answer. See " + LOG_FILE)
        with open(PID_FILE, "w") as fh:
            fh.write(str(process.pid))
        print("Started (process %d)." % process.pid)
    print("Enter this address in Edge: http://%s:%d/edge" % (main_ip() or socket.gethostname(), port()))
    if os.geteuid() != 0:
        print("Note: you are not root, so only services of user %s will be seen." % pwd.getpwuid(os.geteuid()).pw_name)


def stop():
    pid = running()
    if not pid:
        print("Not running.")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(40):
        if not running():
            break
        time.sleep(0.1)
    else:
        sys.exit("Process %d did not stop." % pid)
    os.remove(PID_FILE)
    print("Stopped.")


def status():
    pid = running()
    print("Running (process %d)." % pid if pid else "Not running.")
    sys.exit(0 if pid else 1)


def main():
    load_settings(os.path.join(FOLDER, "settings.env"))
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "--print":
        print(json.dumps(reading(), indent=2))
    elif command == "restart":
        stop()
        start()
    elif command in ("start", "stop", "status"):
        {"start": start, "stop": stop, "status": status}[command]()
    elif command:
        sys.exit("Use: python3 edge_agent.py start, stop, restart, status or --print")
    else:
        serve()


def serve():
    Handler.token = os.environ.get("EDGE_AGENT_TOKEN", "").strip()
    Handler.networks = allowed_networks()
    if not Handler.token and not Handler.networks:
        sys.exit("Set EDGE_AGENT_TOKEN in settings.env first, so that not everyone can read this host.")
    bind = (os.environ.get("EDGE_AGENT_BIND") or "0.0.0.0", port())
    print("edge-agent %s listening on %s:%d" % ((VERSION,) + bind), flush=True)
    Server(bind, Handler).serve_forever()


if __name__ == "__main__":
    main()
