# Edge

Edge tracks servers and domains. For every server it keeps the details: host, CPU, memory, disks, network, and the Java, Python, Node.js, Nginx and Geth services with their ports and memory. A small Python script on each host answers when Edge asks. Nothing is pushed. For every domain it keeps the routing and the certificate's expiry date.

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
   The repository is public, so this needs no sign-in. Never commit passwords, tokens or real server details to it.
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

If `setup/edge_agent.py` changed, copy that one file to each host and run `systemctl restart edge-agent` there.

## Run the host script on a host

Everything a host needs is in the `setup` directory. Installing Edge writes the token into `setup/settings.env`, so copy the directory from the Edge server and not from GitHub. The host needs Python 3.6 or later and no packages. The Edge server must be able to reach port 9105 on it.

1. On the Edge server, copy the directory to the host:
   ```
   ssh root@HOST mkdir -p /opt/edge-setup
   scp /opt/edge/setup/* root@HOST:/opt/edge-setup/
   ```
2. If the host has a NAT IP, set `EDGE_AGENT_NAT_IP` in `/opt/edge-setup/settings.env` there. You can also type it in Edge later.
3. On the host, as root:
   ```
   cd /opt/edge-setup
   python3 edge_agent.py install
   ```
   This makes the systemd service `edge-agent`, starts it, and prints the address to enter in Edge. The service starts at boot, and systemd starts it again within seconds if it ever ends.

Look after it with `systemctl status edge-agent` and `journalctl -u edge-agent`. After changing `settings.env`, run `systemctl restart edge-agent`. The service runs from this directory, so keep it. `python3 edge_agent.py --print` shows what the host reports. The script never sends command lines, because they can hold passwords.

**Many hosts.** `deploy/ansible/edge-agent.yml` does the same on all of them. The top of the file explains the variables.

## Using Edge

| Role | Can do |
|---|---|
| Viewer | See the list, each server and its documents, and all domains, download, export and email |
| Editor | Also add and change domains, check certificates, change values, add notes, upload documents, delete their own uploads, and ask a host for a new reading |
| Super Admin | Also add and delete servers, delete domains, delete any document, choose which rows to keep, and manage templates, list columns, dropdown lists and users |

- **Overview** is the first tab of a server: CPU, memory by service, disks and ports, drawn from its latest reading.
- **Services and ports** holds Java, Python, Node.js, Nginx and Geth services, with minimum and maximum memory for Java. New ones that a later reading finds are added by themselves; ones that a Super Admin unticked stay out.
- **All services** lists everything that runs on the host. Only a Super Admin sees it, and ticks what else belongs in Services and ports. It needs host script 1.4; older scripts still work, but show less.
- **Download** makes a PDF report or an Excel file with everything on the server's page, except All services.
- **Server names** show up to the first dot. Point at a name for the full one, which the search also finds. That name is unique, whatever the capitals, and a terminated server keeps its name. Servers saved before 0.5.2 that share one stay as they are: the list points them out and shows their IP address.
- **Mark as terminated**, at the bottom of a server's page, is for a Super Admin. The row turns light red, Edge stops reading the host, and nothing is deleted. **Restore server** undoes it.
- **Export to Excel** on the list holds every server that the search and filters let through: one row each, and a sheet each for disks, services and other lists.
- **Documents** is a tab of each server, and **Artifacts** lists the documents of all servers. Files can be up to 25 MB. They are kept in the `edge` database, so back that up; updates do not touch them.
- **Domain Hub** shows when the certificate of every domain expires, and flags expired ones and those without data. Open an environment for the routing table, which can be copied. A domain name can exist only once.
- **Certificates** are read by connecting to each domain from the Edge server, when it is added, once a day, and with "Check certificates now". For a domain that Edge cannot reach, type the expiry date. The typed date goes once Edge can read the certificate, unless the domain is set to "A person, always". For certificates of a company authority, set `agent.ca_file`.
- **Search everything**, at the top, looks in servers, domains, services, ports, details, documents and notes. Only a Super Admin also finds what is in All services, templates and users.
- **Templates** decide which fields Edge keeps, their label and tab, and which show in the server list. Make one from any address that answers with JSON. "Standard Linux server" matches the host script.
- **List columns** decides what the server list shows, for everyone. Open it with "Choose columns" on the list.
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
| `setup/` | The host script, to copy to every host |
| `deploy/` | Installer, service and Ansible playbook |
