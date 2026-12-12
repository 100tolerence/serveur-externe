# Sentinel — PC supervision panel + Hermure license server

Flask server + web panel (dark UI) deployed on Render, with a small client
agent that runs on each supervised Windows PC. It also runs the WHOLE license
system of Hermure — keys are generated here, checked here, nothing depends on
an external licensing service.

## Deploy the server (Render, free plan)

1. Push this repository to GitHub.
2. On Render: **New + → Blueprint** → pick the repository. `render.yaml`
   does the rest (Python 3.12, gunicorn start command).
3. Set the environment variables when Render asks for them — see the
   table below.

## Environment variables (Render → your service → Environment)

| Variable | Required | What it does |
| --- | --- | --- |
| `ADMIN_USERNAME` | recommended | Administrator login name (default `admin`). |
| `ADMIN_PASSWORD` | **yes** | Administrator password — creates the admin account at first start. |
| `SECRET_KEY` | recommended | Flask session signing key. `render.yaml` auto-generates one; setting it yourself keeps sessions valid across restarts. |
| `HERMURE_APP_HASH` | recommended | SHA-256 (64 hex characters) of the official Hermure .exe. Set here, it survives Render restarts (the free plan wipes the SQLite disk) even before anyone opens the panel. You can also register the hash from the Keys page by uploading the .exe — same effect. |
| `PYTHON_VERSION` | no | Pinned by `render.yaml` (`3.12.8`). |
| `SENTINEL_ONLINE_THRESHOLD` | no | Seconds without heartbeat before a PC shows offline (default `30`). |

After changing environment variables on Render, **save and redeploy** so the
new values are applied.

## Keys page (admin) — the license system of Hermure

No KeyAuth, no Seller API, no external service: the keys live in this server's
SQLite and the application talks to THIS server.

- **Generate keys** — 1 to 100 keys at once, format
  `HERMURE-XXXXXX-XXXXXX-XXXXXX-XXXXXX-XXXXXX` (digits, lower/upper letters,
  all unique), with a duration in **minutes, hours, days, months, years or
  Lifetime** and an optional note. The duration **starts when the key is first
  used** on a PC — an unused key never ages.
- **Application protection** — upload the official `Hermure.exe` (or paste its
  SHA-256): the hash is computed server-side and remembered. Every redeem sends
  the hash of the redeemer's own .exe; ONLY a perfect match passes, so a
  modified or faked build cannot activate anything.
- **Per key**: Copy, Note, **Suspend / Resume** (immediate, HWID and remaining
  time kept), **HWID reset** (unbind the PC; the next redeem binds the new one),
  **Delete**.
- **Export JSON** — download every key as a JSON backup;
  **Import JSON** — merge an exported file back.
- **Persistence** — keys live in Cloudflare D1 (see the Persistence section), and the
  JSON export/import stays available as an extra backup.

## Application endpoints (used by Hermure)

- `POST /api/app/redeem` — body `{ key, hwid, app_hash, machine }`.
  Checks in order: rate limit (30/min/IP) → key format → .exe hash → key
  existence → suspension → HWID lock → expiry. The first valid redeem binds the
  HWID and starts the duration; the answer carries `expiry` (unix seconds,
  `0` = lifetime).
- `POST /api/app/hwid-reset` — body `{ key, hwid, app_hash, machine }`. Self-service
  HWID reset from the application: **one per key every 7 days**. The new PC takes the
  key, the remaining time is kept. A refusal during the cooldown answers `429` with the
  time left. The panel shows the last reset and the time left before the next one; the
  manual **HWID** action of the panel bypasses the cooldown and is recorded as a reset.
- **Anti-spam** — every reset request counts, even a refused one. **5 requests within one
  hour suspend the key** automatically (reason stored, visible on the panel). Resuming the
  key from the panel clears its counter. The application shows the count from 3 requests on.
- `POST /api/app/hwid-status` — body `{ key, app_hash }`. Read-only: last reset, next reset,
  requests in the last hour, suspension. Does not count as a request.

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
  process control, "Forget" buttons, **Keys**).
- **Viewer**: sees the machine list and can open a PC, but every category is
  locked by default. From the **Users** page an admin can grant, per viewer:
  - `System` — PC name, Windows key, CPU, GPU, storage;
  - `Network` — adapters, IPv4 / IPv6 addresses, MAC, gateway, DNS;
  - `Processes` — process list (read-only);
  - `Process control` — pause / resume / kill processes;
  - `Delete machines` — remove machines from the list.

## Hardening

Strict response headers on every page: `Content-Security-Policy`
(no inline JavaScript anywhere), `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and
`Cache-Control: no-store` on API answers. Login is rate-limited per IP
(6 tries then a 60 s lock), the redeem endpoint is rate-limited too, and
sessions are CSRF-protected.

## Persistence (comptes et clés) — Cloudflare D1

Les **comptes**, les **clés** et les **réglages** (hash du .exe) sont stockés dans
**Cloudflare D1** (SQLite géré par Cloudflare). Ils survivent aux redémarrages, aux
redéploiements et aux remises à zéro du disque Render, **sans rien écrire sur le disque**.

Les **machines** (PC supervisés) restent dans une SQLite locale comme avant : elles se
renvoient toutes seules à chaque heartbeat, il n'y a rien à sauvegarder.

Mise en place pas à pas : voir **[D1.md](D1.md)**. En résumé, trois variables sur Render :
`CF_ACCOUNT_ID`, `CF_D1_DATABASE_ID`, `CF_API_TOKEN`.

Si ces trois variables sont absentes, le serveur démarre quand même avec une SQLite
locale, et il l'annonce dans les journaux : les comptes et clés seront alors perdus au
prochain redémarrage Render.

Le panneau a aussi une route de diagnostic `GET /api/storage` (administrateur) qui teste
la connexion à D1.

## Local test

```
pip install -r requirements.txt
ADMIN_PASSWORD=test1234 SECRET_KEY=dev python server.py
```

Then open http://localhost:5000 (admin / test1234).
