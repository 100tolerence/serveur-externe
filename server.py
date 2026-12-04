#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sentinel — supervision server (Flask), designed to run on Render.

What it does:
  * Receives heartbeats from the PCs (POST /api/heartbeat) and stores them
    in a SQLite database file on disk.
  * Delivers pending commands to the clients (collect system / network /
    process information, or act on a process: pause / resume / kill) and
    stores the results until the panel reads them.
  * Serves the web panel protected by username + password, with roles:
    admins have full access, "readers" only see the machine list plus the
    categories / actions an admin explicitly granted them (System, Network,
    Processes, process control, machine deletion). Readers never get
    access to the Users page.
  * Keeps every machine — including offline ones — in the database for as
    long as the service instance lives. A built-in keep-alive pings the
    public URL every 10 minutes so a Render free instance never spins
    down (which would wipe the ephemeral disk after 15 idle minutes).

Persistence notes (Render free tier, no external tools):
  * All data lives in one SQLite file under data/ (override with the
    SENTINEL_DATA_DIR environment variable). It survives process crashes
    and gunicorn restarts; the keep-alive prevents the spin-down wipe.
  * Accounts listed in the SENTINEL_USERS environment variable are
    re-created automatically at every boot, so the essential accounts
    survive even a full redeploy:  name:password:role[:perms]
    e.g.  SENTINEL_USERS=admin:S3cret!:admin,marie:pw12345:viewer:sysinfo,reseau,proc,delete

Production start (Render):
    gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT

Local start (test):
    ADMIN_PASSWORD=test1234 SECRET_KEY=dev python server.py
"""

import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.request
from datetime import timedelta
from functools import wraps

from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ config
DATA_DIR = os.environ.get("SENTINEL_DATA_DIR") or os.path.join(APP_DIR, "data")
DB_PATH = os.environ.get("SENTINEL_DB_PATH") or os.path.join(DATA_DIR, "sentinel.db")
ONLINE_THRESHOLD = int(os.environ.get("SENTINEL_ONLINE_THRESHOLD", "30"))   # s without signal => offline
HEARTBEAT_HINT = int(os.environ.get("SENTINEL_HEARTBEAT_HINT", "10"))       # advised client interval

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER") or os.environ.get("SENTINEL_SECURE_COOKIES") == "1"),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    # Tiny heartbeat, but a full process list can exceed 100 KB.
    MAX_CONTENT_LENGTH=1024 * 1024,
)


# ------------------------------------------------------------------ database
def _connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _is_duplicate(exc):
    return isinstance(exc, sqlite3.IntegrityError)


def get_db():
    db = getattr(g, "_db", None)
    if db is None:
        db = g._db = _connect()
    return db


@app.teardown_appcontext
def close_db(_exc):
    db = getattr(g, "_db", None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS machines (
        machine_id        TEXT PRIMARY KEY,
        name              TEXT NOT NULL DEFAULT '',
        os_user           TEXT NOT NULL DEFAULT '',
        os_info           TEXT NOT NULL DEFAULT '',
        ip                TEXT NOT NULL DEFAULT '',
        first_seen        DOUBLE PRECISION NOT NULL,
        last_seen         DOUBLE PRECISION NOT NULL,
        client_started_at DOUBLE PRECISION NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        username      TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        role          TEXT NOT NULL DEFAULT 'viewer',
        perms         TEXT NOT NULL DEFAULT '{}',
        created_at    DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS commands (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        machine_id   TEXT NOT NULL,
        command      TEXT NOT NULL,
        params       TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL DEFAULT 'pending',
        result       TEXT NOT NULL DEFAULT '',
        error        TEXT NOT NULL DEFAULT '',
        requested_at DOUBLE PRECISION NOT NULL,
        finished_at  DOUBLE PRECISION NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_commands_machine ON commands(machine_id, command, id)
    """,
)

# Commands the panel can ask a client to run (categories of the PC sheet).
COMMANDS = {
    "sysinfo": "System",
    "reseau": "Network",
    "processus": "Processes",
    "proc_action": "Process action",
}
PROCESS_ACTIONS = ("pause", "resume", "stop")
COMMAND_TTL = 3600          # commands older than one hour are purged
COMMAND_TIMEOUT = 600       # 10 min without an answer from the PC => failure

# Fine-grained permissions a viewer account can be granted.
PERM_KEYS = (
    "view_sysinfo",     # see the System category
    "view_reseau",      # see the Network category
    "view_processus",   # see the Processes category
    "proc_action",      # pause / resume / kill processes
    "delete_machine",   # delete machines from the list
)
PERM_ALIASES = {
    "view_sysinfo": "view_sysinfo", "sysinfo": "view_sysinfo", "system": "view_sysinfo",
    "view_reseau": "view_reseau", "reseau": "view_reseau", "network": "view_reseau",
    "view_processus": "view_processus", "processus": "view_processus", "processes": "view_processus",
    "proc_action": "proc_action", "proc": "proc_action",
    "delete_machine": "delete_machine", "delete": "delete_machine",
}
CMD_PERM = {
    "sysinfo": "view_sysinfo",
    "reseau": "view_reseau",
    "processus": "view_processus",
    "proc_action": "proc_action",
}


def ensure_db():
    db = _connect()
    try:
        for stmt in SCHEMA:
            db.execute(stmt)
        _migrate_users(db)
        _migrate_commands(db)
        db.commit()
        _bootstrap_admin(db)
        _bootstrap_env_users(db)
    finally:
        db.close()


def _migrate_users(db):
    """Adds the perms column to older local databases."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "perms" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN perms TEXT NOT NULL DEFAULT '{}'")


def _migrate_commands(db):
    """Adds the params column to older local databases."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(commands)").fetchall()]
    if "params" not in cols:
        db.execute("ALTER TABLE commands ADD COLUMN params TEXT NOT NULL DEFAULT ''")


def _bootstrap_admin(db):
    """Creates the admin account on first start if no account exists yet."""
    if db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] > 0:
        return
    username = (os.environ.get("ADMIN_USERNAME") or "admin").strip() or "admin"
    password = os.environ.get("ADMIN_PASSWORD")
    generated = False
    if not password:
        password = secrets.token_urlsafe(12)
        generated = True
    db.execute(
        "INSERT INTO users(username, password_hash, role, perms, created_at) VALUES(?, ?, 'admin', '{}', ?)",
        (username, generate_password_hash(password), time.time()),
    )
    db.commit()
    print("=" * 60)
    print("  Admin account created: %s" % username)
    if generated:
        print("  Initial password     : %s" % password)
        print("  Write it down now, it will not be shown again.")
    else:
        print("  Password: set through the ADMIN_PASSWORD variable.")
    print("=" * 60, flush=True)


def _parse_env_users():
    """Parses SENTINEL_USERS (name:password:role[:perm perm ...];...)."""
    raw = os.environ.get("SENTINEL_USERS") or ""
    out = []
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(":")
        if len(parts) < 3:
            continue
        username = _clean(parts[0], 32)
        password = parts[1]
        role = parts[2].strip().lower()
        perms = set()
        for token in (parts[3] if len(parts) > 3 else "").replace(",", " ").split():
            key = PERM_ALIASES.get(token.strip().lower())
            if key:
                perms.add(key)
        if _valid_username(username) and 6 <= len(password) <= 128 and role in ("admin", "viewer"):
            out.append((username, password, role, perms))
    return out


def _bootstrap_env_users(db):
    """Upserts the accounts declared in SENTINEL_USERS at every boot, so the
    essential accounts survive even a full Render redeploy."""
    for username, password, role, perms in _parse_env_users():
        row = db.execute("SELECT username FROM users WHERE username = ?", (username,)).fetchone()
        values = (
            generate_password_hash(password),
            role,
            json.dumps({k: True for k in sorted(perms)}),
        )
        if row:
            db.execute(
                "UPDATE users SET password_hash = ?, role = ?, perms = ? WHERE username = ?",
                values + (username,),
            )
        else:
            db.execute(
                "INSERT INTO users(username, password_hash, role, perms, created_at) VALUES(?, ?, ?, ?, ?)",
                (username, values[0], values[1], values[2], time.time()),
            )
        db.commit()


def _prune_commands(db):
    """Deletes commands that are too old (tiny database, nothing worth keeping)."""
    db.execute("DELETE FROM commands WHERE requested_at < ?", (time.time() - COMMAND_TTL,))


def _expire_stale(db, row):
    """Marks a pending command as failed when the PC never answered."""
    if row is not None and row["status"] == "pending" and time.time() - row["requested_at"] > COMMAND_TIMEOUT:
        db.execute(
            "UPDATE commands SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            ("No response from the PC (timed out).", time.time(), row["id"]),
        )
        db.commit()
        row = db.execute("SELECT * FROM commands WHERE id = ?", (row["id"],)).fetchone()
    return row


# ------------------------------------------------------------------ utilities
def _client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()[:60]
    return (request.remote_addr or "")[:60]


def _clean(value, limit):
    if value is None:
        return ""
    text = " ".join(str(value).split())
    return text[:limit]


def _limit_result(value, depth=0):
    """Cleans a result while PRESERVING its JSON structure (process lists,
    network adapters...). Strings stay truncated, lists/dicts stay bounded."""
    if isinstance(value, str):
        return value[:3000]
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if depth >= 6:
        return _clean(value, 300)
    if isinstance(value, list):
        return [_limit_result(item, depth + 1) for item in value[:1200]]
    if isinstance(value, dict):
        clean = {}
        for key, item in list(value.items())[:80]:
            clean[str(key)[:80]] = _limit_result(item, depth + 1)
        return clean
    return _clean(value, 300)


def _valid_username(name):
    return bool(re.fullmatch(r"[A-Za-z0-9_.\-]{3,32}", name or ""))


def _csrf_ok():
    token = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf", "")
    good = session.get("csrf") or ""
    return bool(token and good and secrets.compare_digest(token, good))


# ------------------------------------------------------------------ anti brute-force (login)
_login_lock = threading.Lock()
_login_attempts = {}
MAX_TRIES = 6
LOCK_SECONDS = 60


def _login_locked_seconds(ip):
    with _login_lock:
        info = _login_attempts.get(ip)
        if info and info["until"] > time.time():
            return int(info["until"] - time.time()) + 1
    return 0


def _login_fail(ip):
    with _login_lock:
        info = _login_attempts.setdefault(ip, {"n": 0, "until": 0.0})
        info["n"] += 1
        if info["n"] >= MAX_TRIES:
            info["until"] = time.time() + LOCK_SECONDS
            info["n"] = 0


def _login_success(ip):
    with _login_lock:
        _login_attempts.pop(ip, None)


# ------------------------------------------------------------------ auth & roles
def current_user():
    uid = session.get("user")
    if not uid:
        return None
    return get_db().execute(
        "SELECT username, role, perms FROM users WHERE username = ?", (uid,)
    ).fetchone()


def effective_perms(user):
    """Set of permission keys for a user row. Admins implicitly have all."""
    if user is None:
        return set()
    if user["role"] == "admin":
        return set(PERM_KEYS)
    try:
        data = json.loads(user["perms"] or "{}")
    except ValueError:
        data = {}
    return {k for k in PERM_KEYS if isinstance(data, dict) and data.get(k)}


def user_can(user, perm):
    if user is None or perm not in PERM_KEYS:
        return False
    return perm in effective_perms(user)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify(error="authentication required"), 401
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("login", next=request.path))
        if user["role"] != "admin":
            if request.path.startswith("/api/"):
                return jsonify(error="insufficient permissions"), 403
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _check_csrf():
    if not _csrf_ok():
        abort(400, description="Invalid CSRF token — please reload the page.")


def _ctx(**extra):
    user = current_user()
    perms = effective_perms(user)
    ctx = {
        "username": user["username"] if user else "",
        "role": user["role"] if user else "",
        "heartbeat_hint": HEARTBEAT_HINT,
        "threshold": ONLINE_THRESHOLD,
        "perms_json": json.dumps({k: True for k in sorted(perms)}),
    }
    ctx.update(extra)
    return ctx


# ------------------------------------------------------------------ public routes
@app.route("/api/heartbeat", methods=["POST"])
def api_heartbeat():
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid machine_id"), 400

    try:
        started = float(data.get("started_at") or 0)
    except (TypeError, ValueError):
        started = 0.0
    if not (0 < started < time.time() + 3600):
        started = 0.0

    now = time.time()
    db = get_db()
    db.execute(
        """
        INSERT INTO machines(machine_id, name, os_user, os_info, ip,
                             first_seen, last_seen, client_started_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(machine_id) DO UPDATE SET
            name              = excluded.name,
            os_user           = excluded.os_user,
            os_info           = excluded.os_info,
            ip                = excluded.ip,
            last_seen         = excluded.last_seen,
            client_started_at = excluded.client_started_at
        """,
        (
            mid,
            _clean(data.get("name"), 120) or "Unknown-PC",
            _clean(data.get("os_user"), 80),
            _clean(data.get("os_info"), 120),
            _client_ip(),
            now,
            now,
            started,
        ),
    )
    db.commit()

    # Pending commands for this PC (requested from the panel).
    pending = db.execute(
        "SELECT id, command, params FROM commands WHERE machine_id = ? AND status = 'pending' ORDER BY id ASC LIMIT 5",
        (mid,),
    ).fetchall()
    commands = []
    for r in pending:
        item = {"id": r["id"], "type": r["command"]}
        if r["params"]:
            try:
                item["params"] = json.loads(r["params"])
            except ValueError:
                pass
        commands.append(item)
    return jsonify(ok=True, server_time=now, commands=commands)


@app.route("/api/machines/<machine_id>/command", methods=["POST"])
@login_required
def api_machine_command_create(machine_id):
    """The panel asks a PC to run a command (collection or process action)."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400

    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid identifier"), 400
    data = request.get_json(silent=True) or {}
    command = str(data.get("command") or "").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400

    user = current_user()
    if not user_can(user, CMD_PERM[command]):
        return jsonify(ok=False, error="you are not allowed to use this category"), 403

    # proc_action carries its own parameters (PID + action).
    params_json = ""
    if command == "proc_action":
        params = data.get("params")
        if not isinstance(params, dict):
            return jsonify(ok=False, error="missing parameters"), 400
        try:
            pid = int(params.get("pid"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="invalid pid"), 400
        if pid <= 0 or pid > 4194304:
            return jsonify(ok=False, error="invalid pid"), 400
        action = str(params.get("action") or "").strip().lower()
        if action not in PROCESS_ACTIONS:
            return jsonify(ok=False, error="unknown action"), 400
        params_json = json.dumps(
            {"pid": pid, "action": action, "name": _clean(params.get("name"), 120)},
            ensure_ascii=False,
        )
    elif data.get("params"):
        return jsonify(ok=False, error="this command takes no parameters"), 400

    db = get_db()
    if not db.execute("SELECT 1 FROM machines WHERE machine_id = ?", (mid,)).fetchone():
        return jsonify(ok=False, error="machine not found"), 404

    _prune_commands(db)
    cur = db.execute(
        "INSERT INTO commands(machine_id, command, params, status, requested_at) VALUES(?, ?, ?, 'pending', ?)",
        (mid, command, params_json, time.time()),
    )
    db.commit()
    return jsonify(ok=True, command_id=cur.lastrowid)


@app.route("/api/machines/<machine_id>/command", methods=["GET"])
@login_required
def api_machine_command_latest(machine_id):
    """The panel follows the latest command of the requested category."""
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid identifier"), 400
    command = (request.args.get("command") or "sysinfo").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400

    user = current_user()
    if command != "proc_action" and not user_can(user, CMD_PERM[command]):
        return jsonify(ok=False, error="you are not allowed to view this category"), 403

    db = get_db()
    row = db.execute(
        "SELECT * FROM commands WHERE machine_id = ? AND command = ? ORDER BY id DESC LIMIT 1",
        (mid, command),
    ).fetchone()
    row = _expire_stale(db, row)
    if row is None:
        return jsonify(ok=True, command=None)

    result = {}
    if row["status"] == "done" and row["result"]:
        try:
            result = json.loads(row["result"])
        except ValueError:
            result = {}
    return jsonify(
        ok=True,
        command={
            "id": row["id"],
            "command": row["command"],
            "status": row["status"],
            "result": result,
            "error": row["error"],
            "requested_at": row["requested_at"],
            "finished_at": row["finished_at"],
        },
    )


@app.route("/api/machines/<machine_id>/commands/<int:command_id>", methods=["GET"])
@login_required
def api_machine_command_one(machine_id, command_id):
    """The panel follows one precise command (e.g. a process action)."""
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid identifier"), 400
    db = get_db()
    row = db.execute(
        "SELECT * FROM commands WHERE id = ? AND machine_id = ?", (command_id, mid)
    ).fetchone()
    row = _expire_stale(db, row)
    if row is None:
        return jsonify(ok=False, error="command not found"), 404
    result = {}
    if row["status"] == "done" and row["result"]:
        try:
            result = json.loads(row["result"])
        except ValueError:
            result = {}
    return jsonify(
        ok=True,
        command={
            "id": row["id"],
            "command": row["command"],
            "status": row["status"],
            "result": result,
            "error": row["error"],
            "requested_at": row["requested_at"],
            "finished_at": row["finished_at"],
        },
    )


@app.route("/api/machines/<machine_id>/command", methods=["DELETE"])
@admin_required
def api_machine_command_forget(machine_id):
    """"Forget" button: clears the latest results of one category."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid identifier"), 400
    command = (request.args.get("command") or "").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400
    db = get_db()
    cur = db.execute("DELETE FROM commands WHERE machine_id = ? AND command = ?", (mid, command))
    db.commit()
    return jsonify(ok=True, deleted=cur.rowcount)


@app.route("/api/command-result", methods=["POST"])
def api_command_result():
    """The client posts the result of a command (same open model as the heartbeat)."""
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid machine_id"), 400
    try:
        cid = int(data.get("command_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="invalid command_id"), 400

    db = get_db()
    row = db.execute("SELECT id, machine_id, status FROM commands WHERE id = ?", (cid,)).fetchone()
    if row is None or row["machine_id"] != mid:
        return jsonify(ok=False, error="command not found"), 404
    if row["status"] != "pending":
        return jsonify(ok=False, error="command already handled"), 409

    if data.get("ok"):
        result = data.get("result")
        if not isinstance(result, dict):
            return jsonify(ok=False, error="invalid result"), 400
        clean = _limit_result(result)
        if len(json.dumps(clean, ensure_ascii=False)) > 400_000:
            return jsonify(ok=False, error="result too large"), 400
        db.execute(
            "UPDATE commands SET status = 'done', result = ?, finished_at = ? WHERE id = ?",
            (json.dumps(clean, ensure_ascii=False), time.time(), cid),
        )
    else:
        db.execute(
            "UPDATE commands SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            (_clean(data.get("error"), 600) or "Unknown error.", time.time(), cid),
        )
    db.commit()
    return jsonify(ok=True)


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user() is not None:
        return redirect(url_for("panel"))

    if request.method == "POST":
        ip = _client_ip()
        locked = _login_locked_seconds(ip)
        if locked:
            flash("Too many attempts — try again in %d s." % locked, "error")
            return render_template("login.html", **_ctx())

        username = _clean(request.form.get("username"), 32)
        password = request.form.get("password") or ""
        row = get_db().execute(
            "SELECT username, password_hash, role FROM users WHERE username = ?",
            (username,),
        ).fetchone()

        if row and check_password_hash(row["password_hash"], password):
            _login_success(ip)
            session.clear()
            session.permanent = True
            session["user"] = row["username"]
            session["role"] = row["role"]
            session["csrf"] = secrets.token_hex(16)
            nxt = request.args.get("next") or request.form.get("next") or "/"
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = "/"
            return redirect(nxt)

        _login_fail(ip)
        flash("Wrong username or password.", "error")
        return render_template("login.html", **_ctx())

    return render_template("login.html", **_ctx())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ------------------------------------------------------------------ panel
@app.route("/")
@login_required
def panel():
    session.setdefault("csrf", secrets.token_hex(16))
    return render_template("panel.html", active="machines", csrf=session["csrf"], **_ctx())


@app.route("/api/machines")
@login_required
def api_machines():
    rows = get_db().execute(
        """
        SELECT machine_id, name, os_user, os_info, ip,
               first_seen, last_seen, client_started_at
        FROM machines
        ORDER BY last_seen DESC
        """
    ).fetchall()
    machines = [dict(r) for r in rows]
    return jsonify(
        now=time.time(),
        threshold=ONLINE_THRESHOLD,
        heartbeat_hint=HEARTBEAT_HINT,
        machines=machines,
    )


@app.route("/api/machines/<machine_id>", methods=["DELETE"])
@login_required
def api_machine_delete(machine_id):
    """Admins, and readers granted the delete_machine permission."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    user = current_user()
    if not user_can(user, "delete_machine"):
        return jsonify(ok=False, error="you are not allowed to delete machines"), 403
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="invalid identifier"), 400
    db = get_db()
    cur = db.execute("DELETE FROM machines WHERE machine_id = ?", (mid,))
    db.execute("DELETE FROM commands WHERE machine_id = ?", (mid,))
    db.commit()
    if cur.rowcount == 0:
        return jsonify(ok=False, error="machine not found"), 404
    return jsonify(ok=True)


# ------------------------------------------------------------------ account management (admin)
@app.route("/utilisateurs", methods=["GET"])
@admin_required
def users_page():
    rows = get_db().execute(
        "SELECT username, role, perms, created_at FROM users ORDER BY created_at ASC"
    ).fetchall()
    users = []
    for r in rows:
        try:
            perms = json.loads(r["perms"] or "{}")
        except ValueError:
            perms = {}
        granted = {k: True for k in PERM_KEYS if isinstance(perms, dict) and perms.get(k)}
        users.append({
            "username": r["username"],
            "role": r["role"],
            "created_at": r["created_at"],
            "perms_json": json.dumps(granted),
        })
    return render_template(
        "users.html",
        active="users",
        users=users,
        csrf=session.get("csrf", ""),
        **_ctx()
    )


@app.route("/utilisateurs/creer", methods=["POST"])
@admin_required
def users_create():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    password = request.form.get("password") or ""
    role = request.form.get("role") or "viewer"

    if not _valid_username(username):
        flash("Invalid username: 3 to 32 characters (letters, digits, . _ -).", "error")
    elif len(password) < 6 or len(password) > 128:
        flash("The password must contain between 6 and 128 characters.", "error")
    elif role not in ("admin", "viewer"):
        flash("Invalid role.", "error")
    else:
        db = get_db()
        try:
            db.execute(
                "INSERT INTO users(username, password_hash, role, perms, created_at) VALUES(?, ?, ?, '{}', ?)",
                (username, generate_password_hash(password), role, time.time()),
            )
            db.commit()
            flash("Account \"%s\" created (%s)." % (username, "administrator" if role == "admin" else "reader"), "ok")
        except Exception as exc:  # noqa: BLE001
            if not _is_duplicate(exc):
                raise
            db.rollback()
            flash("The username \"%s\" already exists." % username, "error")
    return redirect(url_for("users_page"))


@app.route("/utilisateurs/motdepasse", methods=["POST"])
@admin_required
def users_password():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    password = request.form.get("password") or ""
    if len(password) < 6 or len(password) > 128:
        flash("The password must contain between 6 and 128 characters.", "error")
    elif not get_db().execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        flash("Account not found.", "error")
    else:
        get_db().execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (generate_password_hash(password), username),
        )
        get_db().commit()
        flash("Password of \"%s\" updated." % username, "ok")
    return redirect(url_for("users_page"))


@app.route("/utilisateurs/supprimer", methods=["POST"])
@admin_required
def users_delete():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    db = get_db()
    target = db.execute("SELECT username, role FROM users WHERE username = ?", (username,)).fetchone()

    if not target:
        flash("Account not found.", "error")
    elif target["username"] == session.get("user"):
        flash("You cannot delete your own account.", "error")
    elif target["role"] == "admin":
        admins = db.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"]
        if admins <= 1:
            flash("Impossible: this is the last admin account.", "error")
        else:
            db.execute("DELETE FROM users WHERE username = ?", (username,))
            db.commit()
            flash("Account \"%s\" deleted." % username, "ok")
    else:
        db.execute("DELETE FROM users WHERE username = ?", (username,))
        db.commit()
        flash("Account \"%s\" deleted." % username, "ok")
    return redirect(url_for("users_page"))


@app.route("/api/users/<username>/permissions", methods=["POST"])
@admin_required
def api_user_permissions(username):
    """Updates the fine-grained permissions of a reader account."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    username = _clean(username, 32)
    db = get_db()
    target = db.execute("SELECT username, role FROM users WHERE username = ?", (username,)).fetchone()
    if not target:
        return jsonify(ok=False, error="account not found"), 404
    if target["role"] == "admin":
        return jsonify(ok=False, error="administrators always have full access"), 400

    data = request.get_json(silent=True) or {}
    perms_in = data.get("perms")
    if not isinstance(perms_in, dict):
        return jsonify(ok=False, error="invalid permissions"), 400
    granted = {k: True for k in PERM_KEYS if perms_in.get(k)}
    db.execute("UPDATE users SET perms = ? WHERE username = ?",
               (json.dumps(granted), username))
    db.commit()
    return jsonify(ok=True, perms=granted)


# ------------------------------------------------------------------ clean errors
@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="Administrators only.", **_ctx()), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page not found.", **_ctx()), 404


# ------------------------------------------------------------------ Render keep-alive
# A free Render instance spins down after 15 idle minutes and wipes its
# ephemeral disk. The client heartbeats usually keep the service busy, but
# when every PC is offline this thread keeps the instance awake by pinging
# its own public URL every 10 minutes. Disable with SENTINEL_KEEP_ALIVE=0.
def _start_keepalive():
    if os.environ.get("SENTINEL_KEEP_ALIVE") == "0":
        return
    base = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if not base:
        return

    def loop():
        url = base.rstrip("/") + "/login"
        while True:
            try:
                req = urllib.request.Request(url, method="GET")
                urllib.request.urlopen(req, timeout=15).read(1)
            except Exception:
                pass
            time.sleep(600)

    threading.Thread(target=loop, daemon=True, name="sentinel-keepalive").start()


# ------------------------------------------------------------------ startup
ensure_db()
_start_keepalive()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
