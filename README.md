# Sentinel — PC fleet monitoring panel

Sentinel is a self-hosted supervision panel: a small Python client (`client.py`)
runs on each Windows PC (works on Linux/macOS too) and sends a heartbeat every
10 seconds to a Flask server (`server.py`) that you host on Render. The web
panel shows every machine — online **and** offline — and can collect per-PC
information on demand.

## Features

- Machine list with online / offline state, uptime, last signal, public IP.
- Per-PC sheet with three categories:
  - **System**: PC name, MAC address, Windows key, CPU, GPU, storage (C:).
  - **Network**: every adapter with ipconfig-style details (IPv4 / IPv6
    addresses, subnet mask, default gateway, DNS servers, MAC, link speed).
  - **Processes**: PID, name, user, CPU %, memory, state (running / suspended…),
    sortable columns, and per-process **suspend**, **resume** and **kill**.
- Roles: administrators have full access; **readers** only see the machine list
  plus the categories / actions an admin granted them (System, Network,
  Processes, process control, machine deletion). Locked categories show a lock.
  Readers never see the Users page.
- Real confirmation popups (no native browser dialogs), full English interface.

## Files

```
server.py          Flask server (API + panel + SQLite storage)
client.py          Console client to run on each supervised PC
templates/         Jinja2 HTML templates
static/            panel.js, users.js, ui.js (confirm popups), style.css
render.yaml        Render blueprint (free plan)
requirements.txt   Flask + gunicorn
```

## Deploy on Render (free plan)

1. Push this repository to GitHub, then on Render: **New + → Blueprint** and
   pick the repository (`render.yaml` does the rest).
2. Set the environment variables:
   - `ADMIN_PASSWORD` — the initial admin password (Render asks for it).
   - `SECRET_KEY` — generated automatically by the blueprint.
3. Open the app, sign in with `admin` / your password, and create reader
   accounts from the **Users** tab (with fine-grained permissions per reader).

### Persistence on the Render free plan (no external tools, no paid plan)

Everything (accounts, permissions, machines — including offline ones, command
results) lives in a single SQLite file under `data/`:

- The file survives process crashes and gunicorn restarts.
- A built-in **keep-alive** pings the public URL every 10 minutes
  (`RENDER_EXTERNAL_URL`), so the free instance never spins down after 15 idle
  minutes (spin-down wipes the ephemeral disk). Disable with
  `SENTINEL_KEEP_ALIVE=0`.
- Your PCs' heartbeats (every 10 s) also keep the instance awake as long as at
  least one client runs.
- A full **redeploy** (new `git push`) recreates the instance and the disk —
  that is a hard platform limit. To make essential accounts survive it anyway,
  declare them once in the `SENTINEL_USERS` environment variable:

```
SENTINEL_USERS=admin:S3cret!:admin,marie:pw123456:viewer:sysinfo,reseau,proc,delete
```

Format: `name:password:role[:permissions]` separated by `,`, accounts separated
by `;`. Permission shorthands: `sysinfo`, `reseau`, `processus`, `proc`
(process control), `delete` (machine deletion). These accounts are re-created
and updated at every boot. You can also mount a Render Disk and point
`SENTINEL_DATA_DIR` to it if you ever switch to a paid plan.

## Client setup (each supervised PC)

1. Copy `client.py` and set `SERVER_URL` at the top (or use `-u`).
2. Run: `python client.py`
   - `python client.py -n "OFFICE-01"` — custom display name
   - `python client.py -i 15` — heartbeat every 15 s
3. Optional: `pip install psutil` for more accurate CPU / memory / state data.
4. On Windows, run as Administrator to suspend / resume / kill processes owned
   by other users. Suspended processes stay suspended even if the client
   restarts; the client remembers them in `~/.sentinel_suspended.json`.

Nothing else to install — the client has no hard dependency.

## Security notes

- Passwords are hashed (Werkzeug), sessions are HttpOnly + SameSite, forms and
  API calls are CSRF-protected, and login attempts are rate-limited.
- Process control and machine deletion require explicit permissions; the
  client only executes commands received inside its own heartbeat answer.
