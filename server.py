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
  * Runs the WHOLE license system of Hermure (no external KeyAuth): keys are generated
    from the panel (HERMURE-XXXXXX-XXXXXX-XXXXXX-XXXXXX-XXXXXX), the app redeems them on
    POST /api/app/redeem (HWID check + .exe hash check), and admins can suspend / reset
    HWID / delete / export any key from the Keys page.

Render free tier wipes the disk on every restart, so the panel keeps a
snapshot in the browser (localStorage) and offers POST /api/restore to
re-seed users + machines right after a restart — no external service needed.

Start in production (Render):
    gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT

Start locally (test):
    ADMIN_PASSWORD=test1234 SECRET_KEY=dev python server.py
"""

import json
import base64
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import timedelta
from functools import wraps

from flask import (
    Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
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
    # Tiny heartbeat, but the process list of a PC can exceed 16 KB — and the Keys
    # page uploads the Hermure .exe (a few MB) to compute its SHA-256 hash. The
    # generous ceiling stays global; every endpoint validates its own input size.
    MAX_CONTENT_LENGTH=512 * 1024 * 1024,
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


# ------------------------------------------------------------------ Cloudflare D1 (hors disque)
# Les COMPTES, les CLÉS et les réglages (app_kv) vivent dans Cloudflare D1 : SQLite géré
# par Cloudflare, joint par son API REST. Ils survivent aux redémarrages, aux
# redéploiements et aux remises à zéro du disque Render — sans rien écrire sur le disque.
# Les MACHINES (PC supervisés) et leurs commandes restent dans la SQLite locale, comme
# avant : elles se renvoient toutes seules à chaque heartbeat.
D1_ACCOUNT_ID = (os.environ.get("CF_ACCOUNT_ID") or "").strip()
D1_DATABASE_ID = (os.environ.get("CF_D1_DATABASE_ID") or "").strip()
D1_API_TOKEN = (os.environ.get("CF_API_TOKEN") or "").strip()
D1_ENABLED = bool(D1_ACCOUNT_ID and D1_DATABASE_ID and D1_API_TOKEN)
D1_LOCAL_TABLES = ("machines", "commands", "hwid_attempts")   # ceux-ci restent locaux
D1_TIMEOUT = 15                                              # secondes par requête


class _D1Error(Exception):
    pass


def _d1_query(sql, params=()):
    """Une requête SQL vers D1 (API REST Cloudflare). Renvoie (lignes, meta)."""
    url = "https://api.cloudflare.com/client/v4/accounts/%s/d1/database/%s/query" % (
        D1_ACCOUNT_ID, D1_DATABASE_ID)
    body = json.dumps({"sql": sql, "params": list(params)}).encode("utf-8")
    headers = {"Authorization": "Bearer " + D1_API_TOKEN, "Content-Type": "application/json"}
    data = None
    last_err = ""
    for attempt in range(3):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=D1_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            # Cloudflare a répondu une erreur (SQL refusé, token invalide, base introuvable) :
            # inutile de réessayer, on remonte le message exact
            try:
                data = json.loads(exc.read().decode("utf-8"))
            except Exception:
                data = {"success": False, "errors": [{"message": "HTTP %s" % exc.code}]}
            break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_err = str(exc)
            time.sleep(0.5 * (attempt + 1))
    if data is None:
        raise _D1Error("D1 injoignable : %s" % last_err)
    if not data.get("success"):
        msgs = "; ".join(str(e.get("message", e)) for e in (data.get("errors") or [])) or "erreur inconnue"
        raise _D1Error(msgs)
    result = (data.get("result") or [{}])[0] or {}
    if result.get("success") is False:
        raise _D1Error("; ".join(str(e) for e in (result.get("errors") or [])) or "requête refusée")
    return result.get("results") or [], result.get("meta") or {}


class _D1Cursor:
    """Imite le curseur sqlite3 utilisé par le serveur (fetchone, fetchall, rowcount, lastrowid)."""

    def __init__(self, rows, meta):
        self._rows = rows
        self.rowcount = int(meta.get("changes") or 0)
        self.lastrowid = meta.get("last_row_id")

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _D1Connection:
    """Connexion D1 : chaque requête est validée par Cloudflare (pas de transaction multi-requêtes)."""

    def execute(self, sql, params=()):
        try:
            rows, meta = _d1_query(sql, params)
        except _D1Error as exc:
            msg = str(exc)
            if "UNIQUE constraint" in msg or "constraint failed" in msg or "PRIMARY KEY" in msg:
                raise sqlite3.IntegrityError(msg)
            raise sqlite3.OperationalError(msg)
        return _D1Cursor(rows, meta)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


# ── cache de lecture D1 (économie d'appels) ─────────────────────────────────────────────
# Toutes les lectures SELECT sur users / keys / app_kv sont gardées en mémoire pendant
# D1_CACHE_TTL secondes (une ligne, une liste, un compteur). Toute écriture sur la table
# vide SON cache avant et après (un seul processus : l'invalidation est exacte). Le TTL ne
# sert qu'à rattraper une modification faite directement dans le tableau de bord Cloudflare.
D1_CACHE_TTL = 60.0
D1_CACHE_TABLES = ("users", "keys", "app_kv")
_d1_cache = {}                       # table -> {(sql, params): (expire, lignes)}
_d1_cache_lock = threading.Lock()
_D1_WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|REPLACE|ALTER|CREATE|DROP)\b", re.IGNORECASE)


class _CachedCursor:
    """Curseur servi depuis le cache : même forme que _D1Cursor."""

    def __init__(self, rows):
        self._rows = rows
        self.rowcount = 0
        self.lastrowid = None

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


def _d1_cache_clear(table):
    with _d1_cache_lock:
        _d1_cache.pop(table, None)


def _d1_cache_get(table, ckey):
    with _d1_cache_lock:
        entry = _d1_cache.get(table, {}).get(ckey)
    if entry is None or entry[0] < time.time():
        return None
    return entry[1]


def _d1_cache_put(table, ckey, rows):
    with _d1_cache_lock:
        _d1_cache.setdefault(table, {})[ckey] = (time.time() + D1_CACHE_TTL, rows)


class _Router:
    """Aiguille chaque requête : machines/commandes → SQLite locale ; comptes, clés et
    réglages → D1, avec cache de lecture. Le reste du serveur n'a rien à savoir de cela."""

    def __init__(self, local, remote):
        self.local = local
        self.remote = remote
        self.cache_on = remote is not local

    def execute(self, sql, params=()):
        low = sql.lower()
        for table in D1_LOCAL_TABLES:
            if re.search(r"\b%s\b" % table, low):
                return self.local.execute(sql, params)
        if not self.cache_on:
            return self.remote.execute(sql, params)
        touched = [t for t in D1_CACHE_TABLES if re.search(r"\b%s\b" % t, low)]
        if _D1_WRITE.match(sql):
            # écriture : on vide le cache des tables touchées AVANT et APRÈS (lecture concurrente)
            for t in touched:
                _d1_cache_clear(t)
            cur = self.remote.execute(sql, params)
            for t in touched:
                _d1_cache_clear(t)
            return cur
        if len(touched) != 1 or not sql.lstrip().upper().startswith("SELECT"):
            return self.remote.execute(sql, params)
        table = touched[0]
        ckey = (sql, tuple(str(x) for x in params))
        rows = _d1_cache_get(table, ckey)
        if rows is not None:
            return _CachedCursor(rows)
        cur = self.remote.execute(sql, params)
        rows = cur.fetchall()
        _d1_cache_put(table, ckey, rows)
        return _CachedCursor(rows)

    def commit(self):
        self.local.commit()

    def rollback(self):
        self.local.rollback()

    def close(self):
        try:
            self.local.close()
        except Exception:
            pass


def _make_router():
    local = _connect()
    remote = _D1Connection() if D1_ENABLED else local
    return _Router(local, remote)


def get_db():
    db = getattr(g, "_db", None)
    if db is None:
        db = g._db = _make_router()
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
    CREATE TABLE IF NOT EXISTS keys (
        key         TEXT PRIMARY KEY,
        duration    REAL NOT NULL DEFAULT 0,
        unit        TEXT NOT NULL DEFAULT 'day',
        note        TEXT NOT NULL DEFAULT '',
        genby       TEXT NOT NULL DEFAULT '',
        gendate     DOUBLE PRECISION NOT NULL,
        hwid        TEXT NOT NULL DEFAULT '',
        usedby      TEXT NOT NULL DEFAULT '',
        first_used  DOUBLE PRECISION NOT NULL DEFAULT 0,
        last_seen   DOUBLE PRECISION NOT NULL DEFAULT 0,
        last_ip     TEXT NOT NULL DEFAULT '',
        expires     DOUBLE PRECISION NOT NULL DEFAULT 0,
        suspended   INTEGER NOT NULL DEFAULT 0,
        susp_reason TEXT NOT NULL DEFAULT '',
        last_reset  DOUBLE PRECISION NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS hwid_attempts (
        key TEXT NOT NULL,
        ts  DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_hwid_attempts ON hwid_attempts(key, ts)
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
    if D1_ENABLED:
        print("[hermure] comptes, clés et réglages : Cloudflare D1 (hors disque)", flush=True)
    else:
        print("[hermure] D1 non configuré (CF_ACCOUNT_ID / CF_D1_DATABASE_ID / CF_API_TOKEN) : "
              "comptes et clés en SQLite locale — ils seront PERDUS au redémarrage Render", flush=True)
    db = _make_router()
    try:
        for stmt in SCHEMA:
            db.execute(stmt)
        _migrate_users(db)
        _migrate_commands(db)
        _migrate_keys(db)
        db.commit()
        _bootstrap_admin(db)
        _seed_keys_from_env(db)
    finally:
        db.close()


KEYS_ENV = (os.environ.get("HERMURE_KEYS") or "").strip()


def _seed_keys_from_env(db):
    """LE SERVEUR FAIT LUI-MÊME SA LISTE DE CLÉS (demandé) : la variable
    d'environnement HERMURE_KEYS (Render) porte les clés enregistrées — une liste JSON
    du même format que l'export du panneau (ou une liste de chaînes "HERMURE-…"). Elle
    est versée DANS la base au démarrage, sans jamais écraser une clé déjà vivante
    (INSERT OR IGNORE) : après un redémarrage de Render qui vide le disque, les clés
    reviennent TOUTES SEULES et le redeem n'annonce plus jamais « Invalid key » sur une
    clé réellement créée. HERMURE_APP_HASH reste la seconde moitié de la configuration
    (le hash du .exe officiel), qui tient pareil sans ouvrir le panneau."""
    if not KEYS_ENV:
        return
    try:
        data = json.loads(KEYS_ENV)
    except ValueError:
        print("[hermure] HERMURE_KEYS : JSON illisible, aucune clé seedée", flush=True)
        return
    items = data.get("keys") if isinstance(data, dict) else data
    if not isinstance(items, list):
        print("[hermure] HERMURE_KEYS : liste attendue, aucune clé seedée", flush=True)
        return
    now = time.time()
    seeded = 0
    for it in items:
        if isinstance(it, str):
            it = {"key": it}
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "").strip()
        if not _valid_key(key):
            continue
        unit = str(it.get("unit") or "day").strip().lower()
        unit = {"minutes": "min", "minute": "min", "hours": "hour", "hour": "hour",
                "days": "day", "day": "day", "months": "month", "month": "month",
                "years": "year", "year": "year", "lifetime": "lifetime"}.get(unit, unit)
        if unit not in KEY_UNITS:
            unit = "day"
        try:
            duration = float(it.get("duration") or 1)
        except (TypeError, ValueError):
            duration = 1.0
        c = db.execute(
            "INSERT OR IGNORE INTO keys(key, duration, unit, note, genby, gendate) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (key, duration, unit, str(it.get("note") or "env"), "env-seed", float(it.get("gendate") or now)),
        )
        seeded += 1 if c.rowcount else 0
    db.commit()
    n = db.execute("SELECT COUNT(*) AS n FROM keys").fetchone()["n"]
    print("[hermure] HERMURE_KEYS : %d clé(s) seedée(s) — %d clé(s) en base" % (seeded, n), flush=True)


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


def _migrate_keys(db):
    """Adds the last_reset column (HWID reset cooldown) to older local databases."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(keys)").fetchall()]
    if "last_reset" not in cols:
        db.execute("ALTER TABLE keys ADD COLUMN last_reset DOUBLE PRECISION NOT NULL DEFAULT 0")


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
    if "_cu" in g:
        return g._cu
    uid = session.get("user")
    row = None
    if uid:
        row = get_db().execute(
            "SELECT username, role, perms FROM users WHERE username = ?", (uid,)
        ).fetchone()
    g._cu = row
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
        keys_count=db.execute("SELECT COUNT(*) AS n FROM keys").fetchone()["n"],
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


# ------------------------------------------------------------------ Hermure Keys (100% local, no external service)
# The whole license system lives HERE: keys are generated from the panel in the
# HERMURE-XXXXXX-XXXXXX-XXXXXX-XXXXXX-XXXXXX format, the application redeems them on
# POST /api/app/redeem (HWID check + SHA-256 check of its own .exe) and every remote
# action (suspend / resume, HWID reset, note, delete) is a plain SQL UPDATE on this
# server. Nothing ever leaves Render — no KeyAuth, no Seller API, nothing to reach
# outside. Persistence follows the same model as the machines: SQLite on disk AND a
# browser snapshot (localStorage) that re-seeds the table after a Render restart,
# PLUS a JSON export/import for a durable backup in the admin's hands.
import hashlib
import string

KEY_PREFIX = "HERMURE"
KEY_CHARS = string.ascii_letters + string.digits          # 62 characters: 0-9 a-z A-Z
KEY_RE = re.compile(r"HERMURE-[0-9A-Za-z]{6}(?:-[0-9A-Za-z]{6}){4}")
KEY_MAX_CREATE = 100
KEY_UPLOAD_MAX = 256 * 1024 * 1024                        # the .exe stays far below this
KEY_UNITS = {                                             # seconds per unit (lifetime: 0 = never expires)
    "min": 60.0,
    "hour": 3600.0,
    "day": 86400.0,
    "month": 30 * 86400.0,
    "year": 365 * 86400.0,
    "lifetime": 0.0,
}
KEY_UNIT_LABELS = {
    "min": "minute", "hour": "hour", "day": "day",
    "month": "month", "year": "year", "lifetime": "Lifetime",
}
HASH_RE = re.compile(r"[0-9a-fA-F]{64}")
HWID_RESET_COOLDOWN = 7 * 86400.0                         # one self-service HWID reset per 7 days
HWID_MAX_ATTEMPTS = 5                                     # this many reset requests in the window = key suspended
HWID_ATTEMPT_WINDOW = 3600.0                              # the window: one hour
APP_HASH_ENV = (os.environ.get("HERMURE_APP_HASH") or "").strip().lower()

_app_hash = hashlib.sha256


def _kv_get(db, key, default=""):
    row = db.execute("SELECT value FROM app_kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _kv_set(db, key, value):
    db.execute(
        "INSERT INTO app_kv(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# ── key generation ───────────────────────────────────────────────────────────────────────
def _gen_key():
    groups = ["".join(secrets.choice(KEY_CHARS) for _ in range(6)) for _ in range(5)]
    return KEY_PREFIX + "-" + "-".join(groups)


def _valid_key(key):
    return bool(KEY_RE.fullmatch(key or ""))


def _valid_hwid(hwid):
    return bool(hwid) and 8 <= len(hwid) <= 64 and re.fullmatch(r"[ -~]+", hwid or "") is not None


def _duration_seconds(duration, unit):
    """Seconds a fresh key will stay valid once activated (0 = lifetime)."""
    if unit == "lifetime":
        return 0.0
    return float(duration) * KEY_UNITS[unit]


def _key_status(row, now):
    """suspended > expired > unused > active — one word for the panel chip."""
    if row["suspended"]:
        return "suspended"
    if not row["hwid"]:
        return "unused"
    if row["expires"] and now >= row["expires"]:
        return "expired"
    return "active"


def _key_row_json(row, now):
    d = dict(row)
    d["suspended"] = bool(d["suspended"])
    d["status"] = _key_status(row, now)
    last = float(d.get("last_reset") or 0)
    d["next_reset"] = last + HWID_RESET_COOLDOWN if last else 0
    return d


def _fmt_left(secs):
    """Human duration for the cooldown message: '3d 4h', '5h 12m', '40m'."""
    d, rem = divmod(int(secs), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return "%dd %dh" % (d, h)
    if h:
        return "%dh %dm" % (h, m)
    return "%dm" % max(m, 1)


# ── .exe hashes (the anti-forgery lock) ──────────────────────────────────────────────────
def _app_hashes(db):
    """ALL the accepted .exe hashes (v1.8.30, demandé) — the anti-forgery lock accepts
    ANY of them, so a new build is ADDED to the list and the older ones keep working.
    Stored as a JSON list in app_kv['app_hashes'] ({hash, name, size, date} entries, the
    name being the label the admin gives each build). Seeded on first read from the
    LEGACY single-hash keys (app_hash + app_hash_meta) so an existing install migrates
    without any manual step; HERMURE_APP_HASH (env) stays an always-accepted fallback."""
    raw = _kv_get(db, "app_hashes", "")
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, list):
            out = []
            for h in data:
                if not isinstance(h, dict):
                    continue
                hx = str(h.get("hash") or "").strip().lower()
                if not HASH_RE.fullmatch(hx):
                    continue
                out.append({
                    "hash": hx,
                    "name": _clean(str(h.get("name") or ""), 80) or "Hermure.exe",
                    "size": int(h.get("size") or 0),
                    "date": float(h.get("date") or 0.0),
                })
            if out:
                return out
    legacy = _kv_get(db, "app_hash", "").strip().lower()
    if HASH_RE.fullmatch(legacy):
        meta = _app_hash_meta(db)
        return [{
            "hash": legacy,
            "name": _clean(str(meta.get("name") or ""), 80) or "Hermure.exe",
            "size": int(meta.get("size") or 0),
            "date": float(meta.get("date") or 0.0),
        }]
    return []


def _app_hashes_save(db, lst):
    """Persists the list AND mirrors the first entry into the legacy single-hash keys
    (older panels, exports and the browser snapshot keep working unchanged)."""
    lst = list(lst)
    _kv_set(db, "app_hashes", json.dumps(lst))
    if lst:
        first = lst[0]
        _kv_set(db, "app_hash", first["hash"])
        _kv_set(db, "app_hash_meta", json.dumps({"name": first.get("name"), "size": first.get("size"), "date": first.get("date")}))
    else:
        db.execute("DELETE FROM app_kv WHERE key IN ('app_hash', 'app_hash_meta')")


def _app_hash_any(db):
    """Is the anti-forgery lock armed at all? (any registered hash, or the env one)"""
    return bool(_app_hashes(db)) or bool(APP_HASH_ENV)


def _app_hash_accepted(db, app_hash):
    """True when the hash presented by the client matches ANY registered hash (or the
    env one): every build the admin registered can redeem — a modified/fake build whose
    hash is in nobody's list is still refused."""
    if not app_hash:
        return False
    for h in _app_hashes(db):
        if secrets.compare_digest(app_hash, h["hash"]):
            return True
    return bool(APP_HASH_ENV and secrets.compare_digest(app_hash, APP_HASH_ENV))


def _app_hash_effective(db):
    """PRIMARY hash, for display only: the first of the list, else the env one. The
    CHECKS, eux, passent par _app_hash_accepted (ANY hash of the list)."""
    lst = _app_hashes(db)
    if lst:
        return lst[0]["hash"]
    return APP_HASH_ENV


def _app_hash_masked(h):
    if not h:
        return ""
    return h[:8] + "…" + h[-8:]


def _app_hash_meta(db):
    raw = _kv_get(db, "app_hash_meta", "")
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


# ── anti brute-force on the public redeem endpoint ───────────────────────────────────────
_redeem_lock = threading.Lock()
_redeem_hits = {}
REDEEM_MAX_PER_MIN = 30


def _redeem_allowed(ip):
    with _redeem_lock:
        now = time.time()
        if len(_redeem_hits) > 8000:                      # tiny housekeeping, memory stays flat
            for k in [k for k, v in _redeem_hits.items() if not v or now - v[-1] > 600]:
                _redeem_hits.pop(k, None)
        hits = [t for t in _redeem_hits.get(ip, []) if now - t < 60]
        if len(hits) >= REDEEM_MAX_PER_MIN:
            _redeem_hits[ip] = hits
            return False
        hits.append(now)
        _redeem_hits[ip] = hits
        return True


# ── public endpoint used by Hermure ──────────────────────────────────────────────────────

# ── canal H1 : même enveloppe que le client Hermure (core/secure.rs) ────────────────────
# Le secret partagé n'est PAS écrit dans ce fichier : variable d'environnement
# HERMURE_LINK_SECRET (32 caractères, identique au secret compilé dans le client).
LINK_SECRET = os.environ.get("HERMURE_LINK_SECRET") or ""
LINK_WINDOW_S = 300                                       # horodatage accepté : ±5 min
_link_seen = {}                                           # nonce -> instant (anti-rejeu)
_link_lock = threading.Lock()


def _link_secret():
    raw = LINK_SECRET.encode("utf-8")
    return raw if len(raw) == 32 else None


def _link_xor(data, sec, nonce_hex):
    """Flux de clés : sha256(secret ‖ "H1" ‖ nonce ‖ compteur u32 LE), bloc après bloc."""
    out = b""
    counter = 0
    while len(out) < len(data):
        out += hashlib.sha256(sec + b"H1" + nonce_hex.encode("ascii") + counter.to_bytes(4, "little")).digest()
        counter += 1
    return bytes(a ^ b for a, b in zip(data, out))


def _link_mac(sec, msg):
    return hmac.new(sec, msg, hashlib.sha256).hexdigest()


def _link_seal(text, sec):
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)
    ct = _link_xor(text.encode("utf-8"), sec, nonce)
    head = "H1|%s|%s|" % (ts, nonce)
    sig = _link_mac(sec, head.encode("ascii") + ct)
    return head + base64.b64encode(ct).decode("ascii") + "|" + sig


def _link_open(raw, sec):
    """Ouvre l'enveloppe du client : (texte, None) ou (None, message d'erreur)."""
    parts = raw.strip().split("|")
    if len(parts) != 5 or parts[0] != "H1":
        return None, "Invalid envelope."
    _, ts, nonce, b64, sig = parts
    if not re.fullmatch(r"[0-9a-f]{32}", nonce) or not re.fullmatch(r"[0-9a-f]{64}", sig):
        return None, "Invalid envelope."
    try:
        ct = base64.b64decode(b64, validate=True)
    except ValueError:
        return None, "Invalid envelope."
    good = _link_mac(sec, ("H1|%s|%s|" % (ts, nonce)).encode("ascii") + ct)
    if not secrets.compare_digest(good, sig):
        return None, "Signature check failed."
    if not ts.isdigit() or abs(time.time() - int(ts)) > LINK_WINDOW_S:
        return None, "Timestamp out of range."
    now = time.time()
    with _link_lock:
        for k in [k for k, t in _link_seen.items() if now - t > LINK_WINDOW_S]:
            _link_seen.pop(k, None)
        if nonce in _link_seen:
            return None, "Replay detected."
        _link_seen[nonce] = now
    try:
        return _link_xor(ct, sec, nonce).decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "Invalid envelope."


def _link_h1(view):
    """Route de licence : le corps doit arriver dans l'enveloppe H1, la réponse y repart.
    Les refus (signature, horodatage, rejeu, secret absent) sont des JSON clairs ok:false."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        sec = _link_secret()
        if sec is None:
            return jsonify(ok=False, error="License server not configured yet — contact the support."), 503
        raw = request.get_data(as_text=True)
        if not raw.lstrip().startswith("H1|"):
            return jsonify(ok=False, error="Secure channel required."), 400
        txt, err = _link_open(raw, sec)
        if err:
            return jsonify(ok=False, error=err), 403
        try:
            body = json.loads(txt) if txt.strip() else {}
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Invalid request body."), 400
        g.h1_body = body
        resp = app.make_response(view(*args, **kwargs))
        return Response(_link_seal(resp.get_data(as_text=True), sec),
                        status=resp.status_code, mimetype="text/plain")
    return wrapper


def _h1_body():
    return getattr(g, "h1_body", None) or {}


@app.route("/api/app/redeem", methods=["POST"])
@_link_h1
def api_app_redeem():
    """The application asks HERE (and only here). Body: { key, hwid, app_hash, machine }.
    Order of the checks: rate limit → key format → .exe hash → key existence →
    suspension → HWID lock → expiry. The FIRST valid redeem binds the HWID and starts
    the duration; every later redeem re-checks the same HWID."""
    ip = _client_ip()
    if not _redeem_allowed(ip):
        return jsonify(ok=False, error="Too many attempts — slow down and try again in a minute."), 429

    data = _h1_body()
    key = str(data.get("key") or "").strip()
    hwid = str(data.get("hwid") or "").strip()
    app_hash = str(data.get("app_hash") or "").strip().lower()
    machine = _clean(data.get("machine"), 60)

    if not _valid_key(key):
        return jsonify(ok=False, error="Invalid key — check it and try again.", reason="format", key_len=len(key)), 400
    if not _valid_hwid(hwid):
        return jsonify(ok=False, error="Invalid machine identifier."), 400

    db = get_db()
    # v1.8.30 : le verrou anti-falsification accepte TOUT hash enregistré — les builds
    # officiels s'accumulent dans la liste du panneau, un ancien .exe reste donc valable
    if not _app_hash_any(db):
        return jsonify(ok=False, error="License server is not configured yet — contact the support."), 503
    if not _app_hash_accepted(db, app_hash):
        return jsonify(ok=False, error="Application check failed — download the official Hermure."), 403

    row = db.execute("SELECT * FROM keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        # même message pour l'utilisateur ; la raison part seulement dans le journal client
        return jsonify(ok=False, error="Invalid key — check it and try again.", reason="not_found"), 404
    if row["suspended"]:
        reason = row["susp_reason"] or ""
        msg = "This key is suspended."
        if reason:
            msg += " Reason: " + reason
        return jsonify(ok=False, error=msg), 403

    now = time.time()
    if row["hwid"] and row["hwid"] != hwid:
        return jsonify(ok=False, error="This key is locked to another machine. Use Reset HWID (once every 7 days) to move it here."), 403
    if row["expires"] and now >= row["expires"]:
        return jsonify(ok=False, error="This key has expired."), 403

    if not row["hwid"]:
        if row["first_used"] or row["expires"]:
            # re-binding after a HWID RESET: the machine changes, the remaining
            # time does NOT restart — the subscription keeps its original expiry
            expires = row["expires"]
        else:
            # first activation: the HWID is bound NOW and the duration starts NOW
            expires = 0.0 if row["unit"] == "lifetime" else now + _duration_seconds(row["duration"], row["unit"])
        db.execute(
            "UPDATE keys SET hwid = ?, usedby = ?, first_used = CASE WHEN first_used = 0 THEN ? ELSE first_used END, "
            "last_seen = ?, last_ip = ?, expires = ? WHERE key = ?",
            (hwid, machine or "Unknown-PC", now, now, ip, expires, key),
        )
    else:
        expires = row["expires"]
        # écriture D1 limitée : last_seen au plus toutes les 5 min, ou tout de suite si la machine change
        if now - float(row["last_seen"] or 0) > 300 or (machine and machine != row["usedby"]):
            db.execute(
                "UPDATE keys SET last_seen = ?, last_ip = ?, usedby = CASE WHEN ? != '' THEN ? ELSE usedby END WHERE key = ?",
                (now, ip, machine, machine, key),
            )
    db.commit()
    return jsonify(ok=True, expiry=int(expires or 0), lifetime=not expires, server_time=now)


@app.route("/api/app/hwid-reset", methods=["POST"])
@_link_h1
def api_app_hwid_reset():
    """Self-service HWID reset from Hermure, at most ONE per key every 7 days. Body:
    { key, hwid, app_hash, machine }. Same checks as the redeem (rate limit → key format →
    .exe hash → existence → suspension). The new PC takes the key, the remaining time is
    kept, and the cooldown starts now. Asking again from the bound PC costs nothing."""
    ip = _client_ip()
    if not _redeem_allowed(ip):
        return jsonify(ok=False, error="Too many attempts — slow down and try again in a minute."), 429

    data = _h1_body()
    key = str(data.get("key") or "").strip()
    hwid = str(data.get("hwid") or "").strip()
    app_hash = str(data.get("app_hash") or "").strip().lower()
    machine = _clean(data.get("machine"), 60)

    if not _valid_key(key):
        return jsonify(ok=False, error="Invalid key — check it and try again."), 400
    if not _valid_hwid(hwid):
        return jsonify(ok=False, error="Invalid machine identifier."), 400

    db = get_db()
    # v1.8.30 : le verrou anti-falsification accepte TOUT hash enregistré — les builds
    # officiels s'accumulent dans la liste du panneau, un ancien .exe reste donc valable
    if not _app_hash_any(db):
        return jsonify(ok=False, error="License server is not configured yet — contact the support."), 503
    if not _app_hash_accepted(db, app_hash):
        return jsonify(ok=False, error="Application check failed — download the official Hermure."), 403

    row = db.execute("SELECT * FROM keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        return jsonify(ok=False, error="Invalid key — check it and try again."), 404
    if row["suspended"]:
        return jsonify(ok=False, error="This key is suspended."), 403

    now = time.time()
    if row["expires"] and now >= row["expires"]:
        return jsonify(ok=False, error="This key has expired - it cannot be reset."), 403
    if not row["hwid"]:
        return jsonify(ok=False, error="This key is not bound to a PC yet — just redeem it."), 400
    if row["hwid"] == hwid:
        return jsonify(ok=True, expiry=int(row["expires"] or 0), lifetime=not row["expires"],
                       server_time=now, next_reset=int((row["last_reset"] or 0) + HWID_RESET_COOLDOWN) if row["last_reset"] else 0,
                       message="This PC is already bound to your key - nothing to reset.")

    last = float(row["last_reset"] or 0)
    if last and now - last < HWID_RESET_COOLDOWN:
        left = HWID_RESET_COOLDOWN - (now - last)
        return jsonify(ok=False, retry_after=int(left),
                       error="HWID already reset recently - next reset available in %s." % _fmt_left(left)), 429

    db.execute(
        "UPDATE keys SET hwid = ?, usedby = ?, last_reset = ?, last_seen = ?, last_ip = ? WHERE key = ?",
        (hwid, machine or "Unknown-PC", now, now, ip, key),
    )
    db.commit()
    return jsonify(
        ok=True, expiry=int(row["expires"] or 0), lifetime=not row["expires"], server_time=now,
        next_reset=int(now + HWID_RESET_COOLDOWN),
        message="HWID reset - this PC is now bound to your key.",
    )


@app.route("/api/app/check", methods=["POST"])
@_link_h1
def api_app_check():
    """Vérification de MISE À JOUR au démarrage de Hermure (demandé) : le client envoie
    SEULEMENT le hash SHA-256 de son .exe — aucune clé, aucun compteur. Le serveur le
    compare au hash officiel configuré et répond update: true quand ils diffèrent :
    l'application annonce « Hermure must be updated » et l'utilisateur re-télécharge.
    Body: { app_hash }. Réponse: { ok, update, configured }.
    Rate limit : la route est publique — le même limiteur par IP que le redeem la
    protège du scan en force brute (l'app ne la frappe qu'UNE fois par session, la
    limite ne la gêne jamais)."""
    ip = _client_ip()
    if not _redeem_allowed(ip):
        return jsonify(ok=False, error="Too many attempts — slow down and try again in a minute."), 429
    data = _h1_body()
    app_hash = str(data.get("app_hash") or "").strip().lower()
    if not HASH_RE.fullmatch(app_hash):
        return jsonify(ok=False, error="Invalid app hash."), 400
    db = get_db()
    expected = _app_hash_effective(db)
    if not expected:
        return jsonify(ok=True, update=False, configured=False)
    # v1.8.30 : « à jour » = le hash présenté est dans la liste des builds acceptés
    return jsonify(ok=True, update=not _app_hash_accepted(db, app_hash), configured=True)


@app.route("/api/app/hwid-status", methods=["POST"])
@_link_h1
def api_app_hwid_status():
    """Read-only status for the application: last reset, next reset, attempts in the last
    hour. Does NOT count as an attempt. Same checks as the redeem (rate limit, format,
    .exe hash, existence). Body: { key, app_hash }."""
    ip = _client_ip()
    if not _redeem_allowed(ip):
        return jsonify(ok=False, error="Too many attempts - slow down and try again in a minute."), 429
    data = _h1_body()
    key = str(data.get("key") or "").strip()
    app_hash = str(data.get("app_hash") or "").strip().lower()
    if not _valid_key(key):
        return jsonify(ok=False, error="Invalid key - check it and try again."), 400
    db = get_db()
    if not _app_hash_any(db) or not _app_hash_accepted(db, app_hash):
        return jsonify(ok=False, error="Application check failed - download the official Hermure."), 403
    row = db.execute("SELECT * FROM keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        return jsonify(ok=False, error="Invalid key - check it and try again."), 404
    now = time.time()
    last = float(row["last_reset"] or 0)
    attempts = db.execute(
        "SELECT COUNT(*) AS n FROM hwid_attempts WHERE key = ? AND ts >= ?", (key, now - HWID_ATTEMPT_WINDOW)
    ).fetchone()["n"]
    return jsonify(
        ok=True, suspended=bool(row["suspended"]), bound=bool(row["hwid"]),
        last_reset=int(last), next_reset=int(last + HWID_RESET_COOLDOWN) if last else 0,
        cooldown=int(HWID_RESET_COOLDOWN), attempts_1h=int(attempts), max_attempts=HWID_MAX_ATTEMPTS,
        expiry=int(row["expires"] or 0), lifetime=not row["expires"], server_time=now,
    )


# ── Keys page (panel) ────────────────────────────────────────────────────────────────────
@app.route("/keys", methods=["GET"])
@admin_required
def keys_page():
    db = get_db()
    hashes = _app_hashes(db)
    stored = hashes[0]["hash"] if hashes else APP_HASH_ENV
    return render_template(
        "keys.html",
        active="keys",
        csrf=session.get("csrf", ""),
        hash_configured=bool(stored),
        hash_masked=_app_hash_masked(stored),
        hash_meta_name=_clean(hashes[0].get("name"), 80) if hashes else "",
        hash_meta_date=hashes[0].get("date") or 0 if hashes else 0,
        hash_count=len(hashes),
        **_ctx(),
    )


@app.route("/api/keys")
@admin_required
def api_keys_list():
    db = get_db()
    now = time.time()
    rows = db.execute("SELECT * FROM keys ORDER BY gendate DESC, key ASC").fetchall()
    return jsonify(ok=True, keys=[_key_row_json(r, now) for r in rows], count=len(rows))


@app.route("/api/keys/create", methods=["POST"])
@admin_required
def api_keys_create():
    """Generates 1..100 unique keys, in the exact requested format and duration."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    data = request.get_json(silent=True) or {}
    try:
        count = int(data.get("count"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="invalid count"), 400
    if not 1 <= count <= KEY_MAX_CREATE:
        return jsonify(ok=False, error="generate between 1 and %d keys" % KEY_MAX_CREATE), 400
    unit = str(data.get("unit") or "day").strip().lower()
    if unit not in KEY_UNITS:
        return jsonify(ok=False, error="unknown duration unit"), 400
    try:
        duration = float(data.get("duration") or 0)
    except (TypeError, ValueError):
        return jsonify(ok=False, error="invalid duration"), 400
    if unit != "lifetime" and not (0 < duration <= 1_000_000):
        return jsonify(ok=False, error="give a duration between 1 and 1 000 000"), 400
    note = _clean(data.get("note"), 160)
    genby = _clean(session.get("user"), 32)

    db = get_db()
    created = []
    for _ in range(count):
        for _retry in range(60):                        # collision retries (62^30 space: essentially never)
            k = _gen_key()
            try:
                db.execute(
                    "INSERT INTO keys(key, duration, unit, note, genby, gendate) VALUES(?, ?, ?, ?, ?, ?)",
                    (k, duration if unit != "lifetime" else 0.0, unit, note, genby, time.time()),
                )
                created.append(k)
                break
            except sqlite3.IntegrityError:
                continue
    db.commit()
    label = KEY_UNIT_LABELS[unit]
    if unit != "lifetime":
        label = "%g %s%s" % (duration, label, "s" if duration > 1 else "")
    return jsonify(ok=True, keys=created, count=len(created), duration_label=label)


@app.route("/api/keys/action", methods=["POST"])
@admin_required
def api_keys_action():
    """Remote actions on a key: suspend / resume, HWID reset, note, delete."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "")
    key = str(data.get("key") or "").strip()
    note = _clean(data.get("note"), 160)
    reason = _clean(data.get("reason"), 160)
    if action not in ("suspend", "resume", "resethwid", "note", "delete"):
        return jsonify(ok=False, error="unknown action"), 400
    if not _valid_key(key):
        return jsonify(ok=False, error="invalid key"), 400
    db = get_db()
    row = db.execute("SELECT key, hwid, suspended FROM keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        return jsonify(ok=False, error="key not found"), 404

    if action == "suspend":
        db.execute("UPDATE keys SET suspended = 1, susp_reason = ? WHERE key = ?", (reason, key))
        msg = "Key suspended — the next redeem will be refused."
    elif action == "resume":
        db.execute("UPDATE keys SET suspended = 0, susp_reason = '' WHERE key = ?", (key,))
        db.execute("DELETE FROM hwid_attempts WHERE key = ?", (key,))
        msg = "Key resumed — it works again (HWID and remaining time untouched)."
    elif action == "resethwid":
        if not row["hwid"]:
            return jsonify(ok=False, error="this key was never used — no HWID to reset"), 400
        db.execute("UPDATE keys SET hwid = '', last_ip = '', last_reset = ? WHERE key = ?", (time.time(), key))
        msg = "HWID reset — the next redeem will bind the new machine (remaining time untouched)."
    elif action == "note":
        db.execute("UPDATE keys SET note = ? WHERE key = ?", (note, key))
        msg = "Note updated."
    else:  # delete
        db.execute("DELETE FROM keys WHERE key = ?", (key,))
        msg = "Key deleted."
    db.commit()
    return jsonify(ok=True, message=msg)


# ── JSON export / import (durable backup in the admin's hands) ───────────────────────────
def _sanitize_imported_key(u):
    """Validates one exported key entry and returns the tuple to insert, or None."""
    if not isinstance(u, dict):
        return None
    key = str(u.get("key") or "").strip()
    if not _valid_key(key):
        return None
    unit = str(u.get("unit") or "day").strip().lower()
    if unit not in KEY_UNITS:
        unit = "day"
    try:
        duration = float(u.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration < 0 or duration > 1_000_000:
        duration = 0.0
    try:
        gendate = float(u.get("gendate") or time.time())
    except (TypeError, ValueError):
        gendate = time.time()
    try:
        first_used = float(u.get("first_used") or 0)
        last_seen = float(u.get("last_seen") or 0)
        expires = float(u.get("expires") or 0)
    except (TypeError, ValueError):
        first_used = last_seen = expires = 0.0
    hwid = _clean(u.get("hwid"), 64)
    suspended = 1 if u.get("suspended") in (1, "1", True) else 0
    try:
        last_reset = float(u.get("last_reset") or 0)
    except (TypeError, ValueError):
        last_reset = 0.0
    return (
        key, duration, unit, _clean(u.get("note"), 160), _clean(u.get("genby"), 32),
        gendate, hwid, _clean(u.get("usedby"), 60), first_used, last_seen,
        _clean(u.get("last_ip"), 60), expires, suspended, _clean(u.get("susp_reason"), 160),
        last_reset,
    )


_INSERT_KEY = (
    "INSERT OR REPLACE INTO keys(key, duration, unit, note, genby, gendate, hwid, usedby, "
    "first_used, last_seen, last_ip, expires, suspended, susp_reason, last_reset) "
    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _insert_imported(db, entries):
    added = 0
    for u in entries[:5000]:
        row = _sanitize_imported_key(u)
        if row is None:
            continue
        db.execute(_INSERT_KEY, row)
        added += 1
    return added


@app.route("/api/keys/export")
@admin_required
def api_keys_export():
    """Downloads EVERY key as JSON — the backup that survives anything."""
    db = get_db()
    rows = db.execute("SELECT * FROM keys ORDER BY gendate ASC, key ASC").fetchall()
    payload = {
        "kind": "hermure-keys",
        "exported_at": time.time(),
        "settings": {"app_hash": _kv_get(db, "app_hash", ""), "app_hash_meta": _app_hash_meta(db),
                     "app_hashes": _app_hashes(db)},
        "keys": [dict(r) for r in rows],
    }
    stamp = time.strftime("%Y%m%d")
    return app.response_class(
        json.dumps(payload, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=hermure-keys-%s.json" % stamp},
    )


@app.route("/api/keys/import", methods=["POST"])
@admin_required
def api_keys_import():
    """Manual import of an exported JSON file (merge: existing keys are replaced)."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    data = request.get_json(silent=True) or {}
    entries = data.get("keys") if isinstance(data.get("keys"), list) else []
    db = get_db()
    added = _insert_imported(db, entries)
    db.commit()
    return jsonify(ok=True, imported=added)


@app.route("/api/keys/restore", methods=["POST"])
@admin_required
def api_keys_restore():
    """Automatic re-seed from the admin's browser snapshot after a Render restart.
    Applied ONLY while the local table is still empty (nothing to overwrite) and
    re-arms the .exe hash if this instance lost it."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    db = get_db()
    if db.execute("SELECT COUNT(*) AS n FROM keys").fetchone()["n"] > 0:
        return jsonify(ok=False, error="keys already exist — restore skipped"), 409
    data = request.get_json(silent=True) or {}
    entries = data.get("keys") if isinstance(data.get("keys"), list) else []
    added = _insert_imported(db, entries)
    settings_ok = False
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    hashes = settings.get("app_hashes")
    restored_list = False
    if isinstance(hashes, list) and hashes and not _kv_get(db, "app_hashes", ""):
        clean = []
        for entry in hashes:
            if not isinstance(entry, dict):
                continue
            hx = str(entry.get("hash") or "").strip().lower()
            if not HASH_RE.fullmatch(hx):
                continue
            clean.append({
                "hash": hx,
                "name": _clean(str(entry.get("name") or ""), 80) or "Hermure.exe",
                "size": int(entry.get("size") or 0),
                "date": float(entry.get("date") or 0.0),
            })
        if clean:
            _app_hashes_save(db, clean)
            settings_ok = True
            restored_list = True
    if not restored_list:
        # ancien format de snapshot (un seul hash) : la même sauvegarde reste lisible
        h = str(settings.get("app_hash") or "").strip().lower()
        if HASH_RE.fullmatch(h) and not _kv_get(db, "app_hash", ""):
            _kv_set(db, "app_hash", h)
            meta = settings.get("app_hash_meta")
            if isinstance(meta, dict):
                _kv_set(db, "app_hash_meta", json.dumps(meta))
            settings_ok = True
    db.commit()
    return jsonify(ok=True, keys=added, settings=settings_ok)


# ── .exe hash settings (upload → SHA-256, liste MULTI-BUILDS v1.8.30) ──
def _hashes_payload(lst):
    """The list as the panel receives it: each entry with its masked form ready to show."""
    return [{"hash": h["hash"], "masked": _app_hash_masked(h["hash"]), "name": h["name"],
             "size": h["size"], "date": h["date"]} for h in lst]


@app.route("/api/keys/hash", methods=["GET"])
@admin_required
def api_keys_hash_get():
    db = get_db()
    lst = _app_hashes(db)
    primary = lst[0]["hash"] if lst else APP_HASH_ENV
    return jsonify(
        ok=True,
        configured=bool(lst) or bool(APP_HASH_ENV),
        masked=_app_hash_masked(primary),
        full=primary,
        from_env=bool(not lst and APP_HASH_ENV),
        meta={"name": lst[0]["name"], "size": lst[0]["size"], "date": lst[0]["date"]} if lst else {},
        hashes=_hashes_payload(lst),
        env_protected=bool(APP_HASH_ENV),
    )


@app.route("/api/keys/hash", methods=["POST"])
@admin_required
def api_keys_hash_set():
    """Registers the hash of ANOTHER official Hermure .exe (v1.8.30, demandé) : uploads
    ACCUMULATE — a new .exe is ADDED to the accepted list, it NEVER replaces the ones
    already registered (every build that ever worked keeps redeeming). Two ways: upload
    the file (the hash is computed HERE, streamed, the file is never written to disk) or
    paste a 64-hex SHA-256 computed elsewhere. Each entry carries a NAME (the label the
    admin chooses, to know which hash corresponds to which build) and can be deleted
    individually (DELETE with { hash }). A duplicate hash is not re-added: its name is
    refreshed instead."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    db = get_db()
    size = 0
    uploaded = request.files.get("file") is not None
    pasted_name = ""
    if uploaded:
        f = request.files["file"]
        digest = _app_hash()
        while True:
            chunk = f.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > KEY_UPLOAD_MAX:
                return jsonify(ok=False, error="file too large (256 MB max)"), 400
            digest.update(chunk)
        if size == 0:
            return jsonify(ok=False, error="empty file"), 400
        h = digest.hexdigest()
        name = _clean(request.form.get("name"), 80) or _clean(f.filename, 80) or "Hermure.exe"
    else:
        data = request.get_json(silent=True) or {}
        h = str(data.get("hash") or "").strip().lower()
        if not HASH_RE.fullmatch(h):
            return jsonify(ok=False, error="give a valid SHA-256 hash (64 hexadecimal characters) or upload the .exe"), 400
        pasted_name = _clean(str(data.get("name") or ""), 80)
        name = pasted_name or "(pasted)"
    lst = _app_hashes(db)
    existing = next((e for e in lst if e["hash"] == h), None)
    if existing is not None:
        # déjà enregistré : PAS de doublon — on rafraîchit juste son libellé si fourni
        if uploaded or pasted_name:
            existing["name"] = name
        _app_hashes_save(db, lst)
        db.commit()
        return jsonify(ok=True, added=False, configured=True, masked=_app_hash_masked(h), full=h,
                       meta=existing, hashes=_hashes_payload(lst),
                       message="This hash was already registered — its name was refreshed instead.")
    entry = {"hash": h, "name": name, "size": size, "date": time.time()}
    lst.append(entry)
    _app_hashes_save(db, lst)
    db.commit()
    return jsonify(ok=True, added=True, configured=True, masked=_app_hash_masked(h), full=h,
                   meta=entry, hashes=_hashes_payload(lst))


@app.route("/api/keys/hash", methods=["DELETE"])
@admin_required
def api_keys_hash_clear():
    """v1.8.30 (demandé) — l'admin garde la main sur CHAQUE build : DELETE avec { hash }
    retire CETTE entrée de la liste ; sans body, TOUTE la liste est oubliée (le
    comportement historique du bouton Forget)."""
    if not _csrf_ok():
        return jsonify(ok=False, error="invalid CSRF token"), 400
    db = get_db()
    data = request.get_json(silent=True) or {}
    h = str(data.get("hash") or "").strip().lower()
    lst = _app_hashes(db)
    if h:
        before = len(lst)
        lst = [e for e in lst if e["hash"] != h]
        if len(lst) == before:
            return jsonify(ok=False, error="this hash is not in the registered list"), 404
    else:
        lst = []
    _app_hashes_save(db, lst)
    db.commit()
    effective = _app_hash_effective(db)
    return jsonify(ok=True, configured=bool(effective), masked=_app_hash_masked(effective),
                   hashes=_hashes_payload(lst), env_protected=bool(APP_HASH_ENV))


# ── diagnostic du stockage (admin) : sert au tutoriel D1.md pour vérifier la connexion ──
@app.route("/api/storage")
@admin_required
def api_storage():
    """Dit où vivent les comptes et les clés, et teste la connexion à D1 (SELECT 1)."""
    if not D1_ENABLED:
        return jsonify(ok=False, d1=False, error="D1 non configuré : CF_ACCOUNT_ID, CF_D1_DATABASE_ID et CF_API_TOKEN manquent.")
    try:
        _d1_query("SELECT 1 AS ok")
    except _D1Error as exc:
        return jsonify(ok=False, d1=True, error=str(exc))
    return jsonify(ok=True, d1=True, error="")


# ------------------------------------------------------------------ startup
ensure_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
