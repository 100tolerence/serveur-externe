#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sentinel — supervision server (Flask), designed to run on Render.

Roles:
  * Receives heartbeats from the PCs (POST /api/heartbeat) and stores them in SQLite (file on disk).
  * Hands pending commands to the clients (e.g. a system info collect requested from the panel).
  * Serves the web panel protected by username + password.
  * Lets admins create / manage accounts from the Users page, with per-viewer
    permissions (category access, delete machines, process actions).

Render free tier wipes the disk on every restart, so the panel keeps a
snapshot in the browser (localStorage) and offers POST /api/restore to
re-seed users + machines right after a restart — no external service needed.

Start in production (Render):
    gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT

Start locally (test):
    ADMIN_PASSWORD=test1234 SECRET_KEY=dev python server.py
"""

import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import timedelta
from functools import wraps

from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ config
DB_PATH = os.environ.get("SENTINEL_DB_PATH") or os.path.join(APP_DIR, "sentinel.db")
ONLINE_THRESHOLD = int(os.environ.get("SENTINEL_ONLINE_THRESHOLD", "30"))   # s without signal => offline
HEARTBEAT_HINT = int(os.environ.get("SENTINEL_HEARTBEAT_HINT", "10"))       # suggested client interval

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER") or os.environ.get("SENTINEL_SECURE_COOKIES") == "1"),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    # Tiny heartbeat, but the process list of a PC can exceed 16 KB.
    MAX_CONTENT_LENGTH=512 * 1024,
)


# ------------------------------------------------------------------ database
# Simple local SQLite file (wiped on every restart on Render free tier).
def _connect():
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
    CREATE TABLE IF NOT EXISTS app_kv (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_commands_machine ON commands(machine_id, command, id)
    """,
)

# Categories the panel can request from the client (PC detail menu).
COMMANDS = {
    "sysinfo": "System",
    "network": "Network",
    "processes": "Processes",
    "proc_action": "Process action",
}
VIEW_CATEGORIES = ("sysinfo", "network", "processes")
PROCESS_ACTIONS = ("pause", "resume", "stop")
# Legacy French category names used by earlier versions: accepted on input
# (API params, stored perms, restore snapshots) and translated to English.
LEGACY_CATS = {"reseau": "network", "processus": "processes"}
COMMAND_TTL = 3600          # commands older than one hour are purged
COMMAND_TIMEOUT = 600       # 10 min without an answer from the PC => failure


def ensure_db():
    db = _connect()
    try:
        for stmt in SCHEMA:
            db.execute(stmt)
        _migrate_users(db)
        _migrate_commands(db)
        db.commit()
        _bootstrap_admin(db)
    finally:
        db.close()


def _migrate_users(db):
    """Adds the perms column to older local databases and rewrites legacy
    French category names ('reseau', 'processus') to English in stored perms."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "perms" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN perms TEXT NOT NULL DEFAULT '{}'")
    for row in db.execute("SELECT username, perms FROM users").fetchall():
        raw = (row["perms"] or "").strip()
        if not raw:
            db.execute("UPDATE users SET perms = '{}' WHERE username = ?", (row["username"],))
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("cats"), list):
            fixed = [_norm_cat(c) for c in data["cats"]]
            if fixed != data["cats"]:
                data["cats"] = fixed
                db.execute(
                    "UPDATE users SET perms = ? WHERE username = ?",
                    (json.dumps(data), row["username"]),
                )


def _migrate_commands(db):
    """Adds the params column to older local databases and renames legacy
    French command names ('reseau', 'processus') to their English equivalents."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(commands)").fetchall()]
    if "params" not in cols:
        db.execute("ALTER TABLE commands ADD COLUMN params TEXT NOT NULL DEFAULT ''")
    for legacy, current in LEGACY_CATS.items():
        db.execute("UPDATE commands SET command = ? WHERE command = ?", (current, legacy))


def _prune_commands(db):
    """Deletes commands that became too old (tiny database, nothing to keep)."""
    db.execute("DELETE FROM commands WHERE requested_at < ?", (time.time() - COMMAND_TTL,))


def _expire_stale(db, row):
    """Marks as failed a pending command without an answer from the PC for too long."""
    if row is not None and row["status"] == "pending" and time.time() - row["requested_at"] > COMMAND_TIMEOUT:
        db.execute(
            "UPDATE commands SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            ("No answer from the PC (timeout).", time.time(), row["id"]),
        )
        db.commit()
        row = db.execute("SELECT * FROM commands WHERE id = ?", (row["id"],)).fetchone()
    return row


def _bootstrap_admin(db):
    """Creates the admin account on first start if no account exists."""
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
    print("  Administrator account created: %s" % username)
    if generated:
        print("  Initial password: %s" % password)
        print("  Write it down now, it will not be shown again.")
    else:
        print("  Password: set through the ADMIN_PASSWORD variable.")
    print("=" * 60, flush=True)


# ------------------------------------------------------------------ permissions
def _norm_cat(name):
    """Maps a legacy (French) category name to the current English one."""
    return LEGACY_CATS.get(name, name)


def _parse_perms(raw):
    """Reads a user's perms JSON, translates legacy French category names
    and returns a normalized dict."""
    perms = {"cats": [], "delete_machine": False, "proc_actions": False}
    if not raw:
        return perms
    try:
        data = json.loads(raw)
    except ValueError:
        return perms
    if not isinstance(data, dict):
        return perms
    cats = data.get("cats")
    if isinstance(cats, list):
        perms["cats"] = [c for c in (_norm_cat(c) for c in cats) if c in VIEW_CATEGORIES]
    perms["delete_machine"] = bool(data.get("delete_machine"))
    perms["proc_actions"] = bool(data.get("proc_actions"))
    return perms


def _user_perms(user):
    """Parses a user row from current_user() into a normalized perms dict."""
    if user is None:
        return _parse_perms("")
    try:
        return _parse_perms(user["perms"])
    except (KeyError, IndexError):
        return _parse_perms("")


def can_view_cat(user, cat):
    """Admins see everything; viewers only the categories granted to them."""
    if user is None:
        return False
    if user["role"] == "admin":
        return True
    return cat in _user_perms(user)["cats"]


def can_delete_machine(user):
    if user is None:
        return False
    if user["role"] == "admin":
        return True
    return _user_perms(user)["delete_machine"]


def can_proc_actions(user):
    if user is None:
        return False
    if user["role"] == "admin":
        return True
    return _user_perms(user)["proc_actions"]


# ------------------------------------------------------------------ helpers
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
    """Cleans a result while PRESERVING the JSON structure (process lists…).
    Strings stay truncated, lists/dicts are bounded in size."""
    if isinstance(value, str):
        return value[:3000]
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if depth >= 6:
        return _clean(value, 300)
    if isinstance(value, list):
        return [_limit_result(item, depth + 1) for item in value[:400]]
    if isinstance(value, dict):
        clean = {}
        for key, item in list(value.items())[:60]:
            clean[str(key)[:60]] = _limit_result(item, depth + 1)
        return clean
    return _clean(value, 300)


def _valid_username(name):
    return bool(re.fullmatch(r"[A-Za-z0-9_.\-]{3,32}", name or ""))


def _valid_machine_id(mid):
    return bool(re.fullmatch(r"[0-9a-f\-]{8,64}", mid or ""))


# ------------------------------------------------------------------ login anti brute-force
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


# ------------------------------------------------------------------ auth
def current_user():
    uid = session.get("user")
    if not uid:
        return None
    row = get_db().execute(
        "SELECT username, role, perms FROM users WHERE username = ?", (uid,)
    ).fetchone()
    return row


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify(ok=False, error="authentication required"), 401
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
                return jsonify(ok=False, error="insufficient permissions"), 403
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _check_csrf():
    token = request.form.get("csrf", "")
    good = session.get("csrf") or ""
    if not token or not good or not secrets.compare_digest(token, good):
        abort(400, description="Invalid CSRF token — reload the page.")


def _csrf_ok():
    token = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf", "")
    good = session.get("csrf") or ""
    return bool(token and good and secrets.compare_digest(token, good))


def _ctx(**extra):
    user = current_user()
    perms = _parse_perms(user["perms"]) if user is not None and user["role"] != "admin" else {
        "cats": list(VIEW_CATEGORIES), "delete_machine": True, "proc_actions": True,
    }
    ctx = {
        "username": user["username"] if user else "",
        "role": user["role"] if user else "",
        "perms": perms,
        "heartbeat_hint": HEARTBEAT_HINT,
        "threshold": ONLINE_THRESHOLD,
    }
    ctx.update(extra)
    return ctx


# ------------------------------------------------------------------ public routes
@app.route("/api/heartbeat", methods=["POST"])
def api_heartbeat():
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not _valid_machine_id(mid):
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
        item = {"id": r["id"], "type": _norm_cat(r["command"])}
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
    """The panel asks the PC to run a command (collect or action)."""
    user = current_user()
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400

    mid = (machine_id or "").strip().lower()
    if not _valid_machine_id(mid):
        return jsonify(ok=False, error="invalid id"), 400
    data = request.get_json(silent=True) or {}
    command = _norm_cat(str(data.get("command") or "").strip().lower())
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400

    # proc_action carries its own params (PID + action); admins or viewers
    # with the "process actions" permission.
    params_json = ""
    if command == "proc_action":
        if not can_proc_actions(user):
            return jsonify(ok=False, error="this action is not allowed for your account"), 403
        params = data.get("params")
        if not isinstance(params, dict):
            return jsonify(ok=False, error="missing params"), 400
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
    else:
        if not can_view_cat(user, command):
            return jsonify(ok=False, error="this section is locked for your account"), 403
        if data.get("params"):
            return jsonify(ok=False, error="this command takes no params"), 400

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
    """The panel follows the progress of the latest command of the requested type."""
    user = current_user()
    mid = (machine_id or "").strip().lower()
    if not _valid_machine_id(mid):
        return jsonify(ok=False, error="invalid id"), 400
    command = _norm_cat((request.args.get("command") or "sysinfo").strip().lower())
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400
    if command != "proc_action" and not can_view_cat(user, command):
        return jsonify(ok=False, error="this section is locked for your account"), 403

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
    """The panel follows one specific command (e.g. a process action)."""
    user = current_user()
    mid = (machine_id or "").strip().lower()
    if not _valid_machine_id(mid):
        return jsonify(ok=False, error="invalid id"), 400
    db = get_db()
    row = db.execute(
        "SELECT * FROM commands WHERE id = ? AND machine_id = ?", (command_id, mid)
    ).fetchone()
    row = _expire_stale(db, row)
    if row is None:
        return jsonify(ok=False, error="command not found"), 404
    if row["command"] == "proc_action":
        if not can_proc_actions(user):
            return jsonify(ok=False, error="this action is not allowed for your account"), 403
    elif not can_view_cat(user, row["command"]):
        return jsonify(ok=False, error="this section is locked for your account"), 403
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
    """The "Forget" button: clears the latest results of one category."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    mid = (machine_id or "").strip().lower()
    if not _valid_machine_id(mid):
        return jsonify(ok=False, error="invalid id"), 400
    command = _norm_cat((request.args.get("command") or "").strip().lower())
    if command not in COMMANDS:
        return jsonify(ok=False, error="unknown command"), 400
    db = get_db()
    cur = db.execute("DELETE FROM commands WHERE machine_id = ? AND command = ?", (mid, command))
    db.commit()
    return jsonify(ok=True, deleted=cur.rowcount)


@app.route("/api/command-result", methods=["POST"])
def api_command_result():
    """The client returns the result of a command (same open model as the heartbeat)."""
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not _valid_machine_id(mid):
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
        if len(json.dumps(clean, ensure_ascii=False)) > 120_000:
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
        flash("Invalid username or password.", "error")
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
    user = current_user()
    if not can_delete_machine(user):
        return jsonify(ok=False, error="you are not allowed to delete machines"), 403
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    mid = (machine_id or "").strip().lower()
    if not _valid_machine_id(mid):
        return jsonify(ok=False, error="invalid id"), 400
    db = get_db()
    cur = db.execute("DELETE FROM machines WHERE machine_id = ?", (mid,))
    db.execute("DELETE FROM commands WHERE machine_id = ?", (mid,))
    db.commit()
    if cur.rowcount == 0:
        return jsonify(ok=False, error="machine not found"), 404
    return jsonify(ok=True)


# ------------------------------------------------------------------ state / persistence (no external service)
@app.route("/api/state")
@login_required
def api_state():
    db = get_db()
    return jsonify(
        ok=True,
        users_count=db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"],
        machines_count=db.execute("SELECT COUNT(*) AS n FROM machines").fetchone()["n"],
        now=time.time(),
    )


@app.route("/api/users")
@admin_required
def api_users():
    """Full account list (including password hashes) so the admin's browser
    can keep a snapshot and restore it after a Render restart."""
    rows = get_db().execute(
        "SELECT username, password_hash, role, perms, created_at FROM users ORDER BY created_at ASC"
    ).fetchall()
    return jsonify(ok=True, users=[dict(r) for r in rows])


def _restore_users(db, users):
    """Re-seeds accounts from a snapshot. When the database only contains the
    bootstrapped admin, the snapshot admin (same username) refreshes its hash
    so the administrator's custom password survives restarts."""
    existing = db.execute("SELECT username, role FROM users").fetchall()
    fresh = len(existing) <= 1 and (not existing or existing[0]["role"] == "admin")
    fresh_admin_username = existing[0]["username"] if fresh and existing else None
    added = 0
    for u in users:
        if not isinstance(u, dict):
            continue
        username = _clean(u.get("username"), 32)
        phash = str(u.get("password_hash") or "")
        role = str(u.get("role") or "viewer")
        if not _valid_username(username) or not phash.startswith(("pbkdf2:", "scrypt:")):
            continue
        if role not in ("admin", "viewer"):
            role = "viewer"
        perms_raw = u.get("perms") or "{}"
        if not isinstance(perms_raw, str):
            perms_raw = json.dumps(perms_raw)
        perms_raw = _parse_perms(perms_raw)
        try:
            created = float(u.get("created_at") or time.time())
        except (TypeError, ValueError):
            created = time.time()
        if fresh and username == fresh_admin_username:
            db.execute(
                "UPDATE users SET password_hash = ?, role = ?, perms = ? WHERE username = ?",
                (phash, role, json.dumps(perms_raw), username),
            )
        else:
            db.execute(
                "INSERT OR IGNORE INTO users(username, password_hash, role, perms, created_at) VALUES(?, ?, ?, ?, ?)",
                (username, phash, role, json.dumps(perms_raw), created),
            )
        added += 1
    return added


def _restore_machines(db, machines):
    added = 0
    for m in machines:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("machine_id") or "").strip().lower()
        if not _valid_machine_id(mid):
            continue
        try:
            first = float(m.get("first_seen") or 0)
            last = float(m.get("last_seen") or 0)
            started = float(m.get("client_started_at") or 0)
        except (TypeError, ValueError):
            continue
        if not (0 < last <= time.time() + 60):
            continue
        if not (0 < first <= last + 1):
            first = last
        db.execute(
            """
            INSERT OR IGNORE INTO machines(machine_id, name, os_user, os_info, ip,
                                           first_seen, last_seen, client_started_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mid,
                _clean(m.get("name"), 120) or "Unknown-PC",
                _clean(m.get("os_user"), 80),
                _clean(m.get("os_info"), 120),
                _clean(m.get("ip"), 60),
                first,
                last,
                started,
            ),
        )
        added += 1
    return added


@app.route("/api/restore", methods=["POST"])
@admin_required
def api_restore():
    """Restores a snapshot sent by the admin's browser after a server restart.
    Only applied while the database is fresh: no account yet, or only the
    bootstrapped admin re-created from the ADMIN_PASSWORD environment var."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    db = get_db()
    existing = db.execute("SELECT username, role FROM users").fetchall()
    if len(existing) > 1 or (len(existing) == 1 and existing[0]["role"] != "admin"):
        return jsonify(ok=False, error="accounts already exist — restore skipped"), 409
    data = request.get_json(silent=True) or {}
    users = data.get("users") if isinstance(data.get("users"), list) else []
    machines = data.get("machines") if isinstance(data.get("machines"), list) else []
    n_users = _restore_users(db, users[:100])
    n_machines = _restore_machines(db, machines[:500])
    db.commit()
    return jsonify(ok=True, users=n_users, machines=n_machines)


# ------------------------------------------------------------------ account management (admin)
@app.route("/users", methods=["GET"])
@admin_required
def users_page():
    rows = get_db().execute(
        "SELECT username, role, perms, created_at FROM users ORDER BY created_at ASC"
    ).fetchall()
    users = []
    for r in rows:
        item = dict(r)
        item["perms"] = _parse_perms(item["perms"])
        users.append(item)
    return render_template(
        "users.html",
        active="users",
        users=users,
        csrf=session.get("csrf", ""),
        **_ctx()
    )


@app.route("/users/create", methods=["POST"])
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
            flash("Account \"%s\" created (%s)." % (username, "admin" if role == "admin" else "viewer"), "ok")
        except Exception as exc:  # noqa: BLE001
            if not _is_duplicate(exc):
                raise
            db.rollback()
            flash("The username \"%s\" already exists." % username, "error")
    return redirect(url_for("users_page"))


@app.route("/users/password", methods=["POST"])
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


@app.route("/users/permissions", methods=["POST"])
@admin_required
def users_permissions():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    db = get_db()
    target = db.execute("SELECT username, role FROM users WHERE username = ?", (username,)).fetchone()
    if not target:
        flash("Account not found.", "error")
        return redirect(url_for("users_page"))
    if target["role"] != "viewer":
        flash("Administrators always have full access.", "error")
        return redirect(url_for("users_page"))
    cats = [c for c in request.form.getlist("cats") if c in VIEW_CATEGORIES]
    perms = {
        "cats": cats,
        "delete_machine": request.form.get("delete_machine") == "1",
        "proc_actions": request.form.get("proc_actions") == "1",
    }
    db.execute("UPDATE users SET perms = ? WHERE username = ?", (json.dumps(perms), username))
    db.commit()
    granted = ", ".join(COMMANDS[c] for c in VIEW_CATEGORIES if c in cats) or "no category"
    flags = []
    if perms["delete_machine"]:
        flags.append("can delete machines")
    if perms["proc_actions"]:
        flags.append("can control processes")
    extra = (" · " + ", ".join(flags)) if flags else ""
    flash("Permissions of \"%s\" updated: %s%s." % (username, granted, extra), "ok")
    return redirect(url_for("users_page"))


@app.route("/users/delete", methods=["POST"])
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


# ------------------------------------------------------------------ clean errors
@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="Administrators only.", **_ctx()), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page not found.", **_ctx()), 404


@app.errorhandler(400)
def bad_request(e):
    msg = getattr(e, "description", "") or "Bad request."
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error=msg), 400
    return render_template("error.html", code=400, message=msg, **_ctx()), 400


# ------------------------------------------------------------------ hardening headers
@app.after_request
def _security_headers(resp):
    """Ultra-secure panel: nosniff, no framing, no referrer leak, strict CSP and
    no caching of authenticated pages (the whole panel stays behind the login)."""
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


# ------------------------------------------------------------------ KeyAuth (Seller API)
# The KeyAuth category of the panel: every LICENSE of the application, with its duration,
# who generated it, whether it is used / by whom, its note — and the remote actions
# (ban, edit note, delete, HWID reset). The panel PROXIES the KeyAuth Seller API
# (https://keyauth.win/api/seller/ per the official docs) server-side: the seller key
# never reaches the browser. It is stored in the local SQLite AND, for Render (the free
# plan wipes the disk on every restart), in the KEYAUTH_SELLERKEY environment variable —
# env first, so the licenses keep loading after any restart without re-pasting the key.
# NOTE: keyauth.win answers JSON to server-side clients; keyauth.cc (the legacy host,
# /api/seller/global/seller/) stays as a fallback — some datacenter IPs get a Cloudflare
# block page there. IMPORTANT: KeyAuth answers JSON bodies EVEN ON HTTP 4xx/5xx (e.g.
# "Seller key should be 32 characters long" with HTTP 404) — the body must ALWAYS be
# read and parsed, whatever the status code, or real key errors look like outages.
KA_API = "https://keyauth.win/api/seller/"
KA_FALLBACK_API = "https://keyauth.cc/api/seller/global/seller/"
KA_SELLERKEY_ENV = (os.environ.get("KEYAUTH_SELLERKEY") or "").strip()
KA_TIMEOUT = 15
KA_ACTIONS = ("ban", "banuser", "unbanuser", "resethwid", "note", "unban", "delete")


def _kv_get(db, key, default=""):
    row = db.execute("SELECT value FROM app_kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _kv_set(db, key, value):
    db.execute(
        "INSERT INTO app_kv(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _ka_masked(key):
    if not key:
        return ""
    if len(key) <= 12:
        return key[:4] + "…"
    return key[:6] + "…" + key[-4:]


def _ka_get(params):
    """GET on the KeyAuth Seller API (primary host, then the legacy mirror).
    The body is read and parsed on EVERY status code — KeyAuth answers its error
    messages in a JSON body carried by HTTP 404/400 ("Seller key should be 32
    characters long…"), and treating those as network outages is exactly what made
    the licenses never load. Only a non-JSON answer (Cloudflare HTML block page,
    empty body) counts as unreachable. Returns (ok, data_or_message)."""
    import urllib.parse
    import urllib.request
    import urllib.error

    qs = urllib.parse.urlencode(params)
    last = "KeyAuth unreachable"
    for base in (KA_API, KA_FALLBACK_API):
        req = urllib.request.Request(
            base + "?" + qs, headers={"User-Agent": "Sentinel-Panel/2.0", "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=KA_TIMEOUT) as resp:
                body = resp.read(2_000_000)
        except urllib.error.HTTPError as exc:
            # a JSON error body rides on the HTTP error: read it instead of dropping it
            try:
                body = exc.read(2_000_000)
            except Exception:  # noqa: BLE001
                last = "KeyAuth unreachable (HTTP %s)." % exc.code
                continue
        except Exception as exc:  # noqa: BLE001
            # a Cloudflare challenge page answers HTML (or the connection dies): named clearly
            last = "KeyAuth unreachable (%s)." % exc.__class__.__name__
            continue
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            last = "KeyAuth answered a block page (Cloudflare) — try again later."
            continue
        if not isinstance(data, dict):
            last = "KeyAuth answered a block page (Cloudflare) — try again later."
            continue
        return bool(data.get("success")), data
    return False, {"message": last}


# Field order of a positional (list) row of the Seller API "fetchallkeys" answer
# (key, expiry in days, level, generated by, used-at unix or 0, generated-at unix,
# used by, note, status).
KA_LIST_FIELDS = ("key", "expiry", "level", "genby", "usedat", "gendate", "usedby", "note", "status")


def _ka_key_info(raw):
    """Normalizes one license row of the Seller API across field-name variants —
    rows come either as objects ({"key": …, "expiry": …}) or as positional lists."""
    if isinstance(raw, (list, tuple)):
        raw = {name: (raw[i] if i < len(raw) else "") for i, name in enumerate(KA_LIST_FIELDS)}
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "")
    status_l = status.lower()
    # "Not Used" CONTAINS "used" as a substring: test the exact forms
    is_used = (status_l == "used") or ("used" in status_l and "not used" not in status_l)
    return {
        "key": str(raw.get("key") or ""),
        "expiry": str(raw.get("expiry") or raw.get("duration") or ""),
        "genby": str(raw.get("genby") or raw.get("genkey") or ""),
        "gendate": str(raw.get("gendate") or ""),
        "status": status,
        "used": is_used or bool(raw.get("usedby_by")) or bool(raw.get("used_by")),
        "usedby": str(raw.get("usedby_by") or raw.get("used_by") or raw.get("usedby") or ""),
        "note": str(raw.get("note") or ""),
        "level": str(raw.get("level") or ""),
        "banned": bool(raw.get("banned")) or ("ban" in status_l and "unban" not in status_l),
    }


def _ka_sellerkey(db):
    """The effective Seller key: the one saved from the panel, else the KEYAUTH_SELLERKEY
    environment variable (survives the Render restarts that wipe the SQLite disk)."""
    stored = _kv_get(db, "keyauth_sellerkey")
    if stored:
        return stored
    return KA_SELLERKEY_ENV


@app.route("/keyauth", methods=["GET"])
@admin_required
def keyauth_page():
    db = get_db()
    stored = _ka_sellerkey(db)
    return render_template(
        "keyauth.html",
        active="keyauth",
        csrf=session.get("csrf", ""),
        configured=bool(stored),
        masked=_ka_masked(stored),
        **_ctx(),
    )


@app.route("/api/keyauth/status")
@login_required
def api_keyauth_status():
    if current_user()["role"] != "admin":
        return jsonify(ok=False, error="administrators only"), 403
    db = get_db()
    stored = _ka_sellerkey(db)
    return jsonify(ok=True, configured=bool(stored), masked=_ka_masked(stored))


@app.route("/api/keyauth/settings", methods=["POST"])
@admin_required
def api_keyauth_settings():
    """Stores (or clears with an empty value) the KeyAuth Seller key, server-side only.
    The key is validated against KeyAuth's own rules BEFORE anything is stored — and
    then checked LIVE (the exact call Load uses): the panel only shows "Connected"
    when KeyAuth actually accepted the key. This is what catches the #1 mistake: the
    64-hex application SECRET pasted where the 32-character Seller key belongs."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    data = request.get_json(silent=True) or {}
    sellerkey = str(data.get("sellerkey") or "").strip()
    db = get_db()
    if sellerkey:
        if len(sellerkey) == 64 and re.fullmatch(r"[0-9a-fA-F]{64}", sellerkey):
            return jsonify(ok=False, error=(
                "That is the application SECRET (64 hex characters), NOT the Seller key. "
                "Copy the 32-character Seller key in the KeyAuth dashboard: your app → "
                "App Settings → Seller (https://keyauth.cc/app/?page=app-settings#seller)."
            )), 400
        if len(sellerkey) != 32:
            return jsonify(ok=False, error=(
                "The Seller key must be EXACTLY 32 characters long. Copy it from the "
                "KeyAuth dashboard: your app → App Settings → Seller "
                "(https://keyauth.cc/app/?page=app-settings#seller)."
            )), 400
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", sellerkey):
            return jsonify(ok=False, error="this does not look like a Seller key"), 400
        # live check: KeyAuth must answer (fetchallkeys — the same call Load uses)
        ok, resp = _ka_get({"sellerkey": sellerkey, "type": "fetchallkeys", "format": "JSON"})
        ka_msg = str(resp.get("message") or "")
        unreachable = "unreachable" in ka_msg.lower() or "block" in ka_msg.lower()
        if ok or unreachable:
            # accepted (or KeyAuth temporarily down — the key is kept, Load will retry)
            _kv_set(db, "keyauth_sellerkey", sellerkey)
            db.commit()
            n = None
            keys = resp.get("keys")
            if ok and isinstance(keys, (list, tuple)):
                n = len(keys)
            msg = ("Connected — %d license(s) found." % n) if n is not None else (ka_msg or "KeyAuth is unreachable right now — the key is saved, press Load to retry.")
            return jsonify(ok=True, configured=True, connected=ok, masked=_ka_masked(sellerkey), message=msg)
        # KeyAuth itself refused the key: do NOT keep a dead one, surface its exact message
        db.execute("DELETE FROM app_kv WHERE key = 'keyauth_sellerkey'")
        db.commit()
        return jsonify(ok=False, error=ka_msg or "KeyAuth rejected this Seller key."), 400
    db.execute("DELETE FROM app_kv WHERE key = 'keyauth_sellerkey'")
    db.commit()
    # "Forget" clears the stored key — but the KEYAUTH_SELLERKEY environment variable,
    # when set (Render), keeps providing the key: report the EFFECTIVE state.
    effective = _ka_sellerkey(db)
    return jsonify(ok=True, configured=bool(effective), masked=_ka_masked(effective))


@app.route("/api/keyauth/keys")
@admin_required
def api_keyauth_keys():
    """All the licenses of the application (Seller API type=fetchallkeys, format=JSON)."""
    db = get_db()
    sellerkey = _ka_sellerkey(db)
    if not sellerkey:
        return jsonify(ok=False, error="no Seller key configured"), 400
    ok, data = _ka_get({"sellerkey": sellerkey, "type": "fetchallkeys", "format": "JSON"})
    if not ok:
        return jsonify(ok=False, error=str(data.get("message") or "fetch failed")), 502
    raw = data.get("keys") if isinstance(data.get("keys"), (list, tuple)) else []
    keys = [k for k in (_ka_key_info(x) for x in raw) if k]
    return jsonify(ok=True, keys=keys, count=len(keys))


@app.route("/api/keyauth/action", methods=["POST"])
@admin_required
def api_keyauth_action():
    """Remote actions on a license or its user: ban / unban license, ban / unban user,
    set note, delete license, HWID reset. Type strings follow the official Seller API
    (ban / unban / setnote / del / resetuser / banuser / unbanuser). Every call is
    CSRF-checked and audited."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "")
    key = str(data.get("key") or "").strip()
    user = str(data.get("user") or "").strip()
    reason = _clean(data.get("reason"), 120)
    note = _clean(data.get("note"), 160)
    if action not in KA_ACTIONS:
        return jsonify(ok=False, error="unknown action"), 400
    db = get_db()
    sellerkey = _ka_sellerkey(db)
    if not sellerkey:
        return jsonify(ok=False, error="no Seller key configured"), 400

    params = {"sellerkey": sellerkey}
    if action == "ban":
        if not key:
            return jsonify(ok=False, error="missing key"), 400
        params.update({"type": "ban", "key": key, "reason": reason, "userToo": "true"})
    elif action == "banuser":
        if not user:
            return jsonify(ok=False, error="missing user"), 400
        params.update({"type": "banuser", "user": user, "reason": reason})
    elif action == "unbanuser":
        if not user:
            return jsonify(ok=False, error="missing user"), 400
        params.update({"type": "unbanuser", "user": user})
    elif action == "resethwid":
        if not user:
            return jsonify(ok=False, error="missing user"), 400
        params.update({"type": "resetuser", "user": user})
    elif action == "note":
        if not key:
            return jsonify(ok=False, error="missing key"), 400
        params.update({"type": "setnote", "key": key, "note": note})
    elif action == "unban":
        if not key:
            return jsonify(ok=False, error="missing key"), 400
        params.update({"type": "unban", "key": key})
    elif action == "delete":
        if not key:
            return jsonify(ok=False, error="missing key"), 400
        params.update({"type": "del", "key": key, "userToo": "false"})

    ok, resp = _ka_get(params)
    msg = str(resp.get("message") or ("done" if ok else "failed"))
    # audit trail (local, tiny): who did what, on which target, with what answer
    db.execute(
        "INSERT INTO commands(machine_id, command, params, status, result, error, requested_at, finished_at) "
        "VALUES('keyauth', ?, ?, ?, ?, '', ?, ?)",
        (action, _clean(json.dumps({"key": _ka_masked(key), "user": user, "reason": reason, "note": note}), 160),
         "done" if ok else "error", _clean(msg, 200), time.time(), time.time()),
    )
    db.commit()
    return jsonify(ok=ok, message=msg)


# ------------------------------------------------------------------ startup
ensure_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
