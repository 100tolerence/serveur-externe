# Sentinel — PC supervision panel

Flask server + web panel (dark UI) deployed on Render, with a small client
agent that runs on each supervised Windows PC.

## Deploy the server (Render, free plan)

1. Push this repository to GitHub.
2. On Render: **New + → Blueprint** → pick the repository. `render.yaml`
   does the rest (Python 3.12, gunicorn start command).
3. Set the `ADMIN_PASSWORD` environment variable when Render asks for it —
   this creates your administrator account (`ADMIN_USERNAME`, default `admin`).

## Run the client on a supervised PC

```
pip install requests psutil
set SENTINEL_SERVER=https://your-app.onrender.com
python client.py
```

- `psutil` is optional but strongly recommended (real CPU %, per-process
  status, reliable pause/resume/kill). Without it the client falls back to
  `tasklist` and Windows APIs.
- To suspend or kill processes of other users, start the client **as
  administrator**.
- The machine id is stored in `%APPDATA%\Sentinel\machine_id` so the PC
  keeps its identity across restarts.

## Roles and permissions

- **Administrator**: full access (accounts, machine deletion, all categories,
  process control, "Forget" buttons, **KeyAuth**).
- **Viewer**: sees the machine list and can open a PC, but every category is
  locked by default. From the **Users** page an admin can grant, per viewer:
  - `System` — PC name, Windows key, CPU, GPU, storage;
  - `Network` — adapters, IPv4 / IPv6 addresses, MAC, gateway, DNS;
  - `Processes` — process list (read-only);
  - `Process control` — pause / resume / kill processes;
  - `Delete machines` — remove machines from the list.

## KeyAuth page (admin)

The **KeyAuth** category manages the licenses of the application
(keyauth.cc). Save the **Seller key** (KeyAuth dashboard → Seller → your
seller API key) once in the page header: it is stored server-side in the local
SQLite and is never sent back to the browser — every call to the Seller API is
proxied by the server (`/api/keyauth/*`), CSRF-checked, admin-only.

The table shows every license with its **duration**, who **generated** it and
when, its **status** (Used / Unused / Banned), **who uses it**, its **note**
and its **level** — with the remote actions per row:

- **Note** — set the note attached to the license;
- **Edit** — change the duration (days);
- **Ban** — ban the license and its user (reason optional);
- **HWID** — reset the HWID of the user behind the license;
- **Ban user / Unban** — ban or unban the user;
- **Delete** — remove the license permanently.

Every action is written to a local audit trail in the database.

## Hardening

Strict response headers on every page: `Content-Security-Policy`
(no inline JavaScript anywhere), `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and
`Cache-Control: no-store` on API answers. Login is rate-limited per IP
(6 tries then a 60 s lock) and sessions are CSRF-protected.

## Memory across restarts (important)

Render's **free plan wipes the disk on every restart**: the SQLite database
(accounts, machines, collected results) is reset. Sentinel therefore keeps a
snapshot in the **browser's localStorage**:

- every known PC stays displayed (offline PCs included), even after a server
  restart or a database wipe;
- when an administrator opens the panel and the server database is empty
  (fresh restart), the panel **automatically re-uploads** the snapshot:
  accounts + remembered machines are restored in a few seconds, with no
  external service and no paid plan.

Limits to be aware of:

- restoration needs the usual admin browser (the one holding the snapshot)
  to open the panel at least once after each restart;
- a brand-new browser/device will only see machines once they send a
  heartbeat again (or once the admin's panel visit has restored the snapshot);
- collected category results (System / Network / Processes) are not restored:
  just click **Collect** again.

## Local test

```
pip install -r requirements.txt
ADMIN_PASSWORD=test1234 SECRET_KEY=dev python server.py
```

Then open http://localhost:5000 (admin / test1234).
