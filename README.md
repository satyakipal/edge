# Edge

Edge tracks the details of every server: host, CPU, memory, disks, network, services with their ports, and Java services with their minimum and maximum memory. A small Python script on each host answers when Edge asks. Nothing is pushed.

Edge uses its own MongoDB database, `edge`. It can sit on the same MongoDB server as Pulse, but it never opens Pulse's database.

## Install Edge on a server

You need root, Python 3.9 and an address for MongoDB. Edge uses port 6002.

1. Install Python and Git if they are missing:
   ```
   dnf install -y python39 git
   ```
2. Get the code. It must be in `/opt/edge`:
   ```
   git clone https://github.com/satyakipal/edge.git /opt/edge
   ```
   The repository is private, so Git asks you to sign in. Enter your GitHub username, and a [personal access token](https://github.com/settings/personal-access-tokens) as the password. The token needs read access to the contents of this repository only. Do not put the token in the address, because Git would save it on the server.
3. Install and start it:
   ```
   cd /opt/edge && bash deploy/install.sh
   ```
   If MongoDB is not on this server or needs a login, give its address:
   ```
   EDGE_MONGO_URI='mongodb://USER:PASSWORD@HOST:27017/?authSource=admin' bash deploy/install.sh
   ```
   The MongoDB user must be allowed to read and write the database `edge`.
4. Open `http://SERVER:6002` and sign in with the user and password the installer printed. You choose a new password straight away.

Settings are in `/etc/edge/config.yaml`. After changing them, run `systemctl restart edge`. The log is `journalctl -u edge`.

## Get new changes

```
cd /opt/edge
git pull && bash deploy/install.sh
```

The installer updates the packages and restarts Edge. Settings, users and data are kept.

If the `agent` folder changed, copy it to each host again and run `bash install_agent.sh` there. The host keeps its settings.

## Install the host script

It needs Python 3.6 or later, no packages, and runs as its own user on port 9105. The Edge server must be able to reach that port.

The token is the same on every host. Read it on the Edge server:

```
grep -A4 '^agent:' /etc/edge/config.yaml
```

**One host.** Copy the `agent` folder there, then:

```
EDGE_AGENT_TOKEN='the token' EDGE_AGENT_NAT_IP='the NAT IP' bash install_agent.sh
```

A host cannot find out its own NAT IP, so give it here or type it in Edge. The installer prints the address to use in Edge. Its settings are in `/etc/edge-agent.env`.

**Many hosts.** Use `deploy/ansible/edge-agent.yml`. The top of the file explains the variables.

To see what a host reports: `python3 /opt/edge-agent/edge_agent.py --print`. The script never sends command lines, because they can hold passwords.

## Using Edge

| Role | Can do |
|---|---|
| Viewer | See the list and each server, download and email the details |
| Editor | Also change values, add notes and ask a host for a new reading |
| Super Admin | Also add and delete servers, choose which rows to keep, and manage templates, dropdown lists and users |

- **Templates** decide which fields Edge keeps, their label and tab, and which show in the server list. Make one from any address that answers with JSON. "Standard Linux server" matches the host script.
- **Add server through URL:** enter `http://HOST:9105/edge`, choose the template, check the tabs, untick rows to ignore, and save.
- **A new reading** keeps the values people edited and shows the host's value beside them.
- **Email** works once the `mail` section of the settings is filled in.

## Work on the code

```
python3.9 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
EDGE_TEST_MONGO=mongodb://127.0.0.1:27017 .venv/bin/python -m pytest
```

The tests need a MongoDB they can write to. They use databases of their own and remove them.

| Folder | What it holds |
|---|---|
| `edge/` | The portal: `views/` pages, `servers.py` and `shape.py` the server records, `static/` the look |
| `agent/` | The host script and its installer |
| `deploy/` | Installer, service and Ansible playbook |
