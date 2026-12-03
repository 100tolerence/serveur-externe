#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sentinel — serveur de supervision (Flask), prévu pour tourner sur Render.

Rôles :
  * Reçoit les heartbeats des PC (POST /api/heartbeat) et les enregistre en SQLite (fichier sur disque).
  * Transmet au client les commandes en attente (ex. : collecte d'infos système demandée depuis le panel).
  * Aucune persistance voulue : sur Render gratuit, les données sont effacées à chaque redémarrage.
  * Sert le panel web protégé par identifiant + mot de passe.
  * Permet à l'admin de créer / gérer les comptes depuis l'onglet Utilisateurs.

Lancement en production (Render) :
    gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT

Lancement en local (test) :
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
ONLINE_THRESHOLD = int(os.environ.get("SENTINEL_ONLINE_THRESHOLD", "30"))   # s sans signal => hors ligne
HEARTBEAT_HINT = int(os.environ.get("SENTINEL_HEARTBEAT_HINT", "10"))       # intervalle conseillé au client

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER") or os.environ.get("SENTINEL_SECURE_COOKIES") == "1"),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    # Heartbeat minuscule, mais la liste des processus d'un PC peut dépasser 16 Ko.
    MAX_CONTENT_LENGTH=512 * 1024,
)


# ------------------------------------------------------------------ base de données
# Simple fichier SQLite local (effacé à chaque redémarrage sur Render gratuit).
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

# Catégories que le panel peut demander au client (menu de la fiche PC).
COMMANDS = {
    "sysinfo": "Système",
    "reseau": "Réseau",
    "processus": "Processus",
    "proc_action": "Action processus",
}
PROCESS_ACTIONS = ("pause", "resume", "stop")
COMMAND_TTL = 3600          # les commandes de plus d'une heure sont purgées
COMMAND_TIMEOUT = 600       # 10 min sans réponse du PC => échec


def ensure_db():
    db = _connect()
    try:
        for stmt in SCHEMA:
            db.execute(stmt)
        _migrate_commands(db)
        db.commit()
        _bootstrap_admin(db)
    finally:
        db.close()


def _migrate_commands(db):
    """Ajoute la colonne params aux vieilles bases locales (Render repart de zéro)."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(commands)").fetchall()]
    if "params" not in cols:
        db.execute("ALTER TABLE commands ADD COLUMN params TEXT NOT NULL DEFAULT ''")


def _prune_commands(db):
    """Supprime les commandes trop anciennes (base minuscule, rien à garder)."""
    db.execute("DELETE FROM commands WHERE requested_at < ?", (time.time() - COMMAND_TTL,))


def _expire_stale(db, row):
    """Passe en erreur une commande en attente sans réponse du PC depuis trop longtemps."""
    if row is not None and row["status"] == "pending" and time.time() - row["requested_at"] > COMMAND_TIMEOUT:
        db.execute(
            "UPDATE commands SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            ("Aucune réponse du PC (délai dépassé).", time.time(), row["id"]),
        )
        db.commit()
        row = db.execute("SELECT * FROM commands WHERE id = ?", (row["id"],)).fetchone()
    return row


def _bootstrap_admin(db):
    """Crée le compte admin au premier démarrage si aucun compte n'existe."""
    if db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] > 0:
        return
    username = (os.environ.get("ADMIN_USERNAME") or "admin").strip() or "admin"
    password = os.environ.get("ADMIN_PASSWORD")
    generated = False
    if not password:
        password = secrets.token_urlsafe(12)
        generated = True
    db.execute(
        "INSERT INTO users(username, password_hash, role, created_at) VALUES(?, ?, 'admin', ?)",
        (username, generate_password_hash(password), time.time()),
    )
    db.commit()
    print("=" * 60)
    print("  Compte administrateur cree : %s" % username)
    if generated:
        print("  Mot de passe initial      : %s" % password)
        print("  Notez-le maintenant, il ne sera plus affiche.")
    else:
        print("  Mot de passe : defini via la variable ADMIN_PASSWORD.")
    print("=" * 60, flush=True)


# ------------------------------------------------------------------ utilitaires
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
    """Nettoie un résultat en PRÉSERVANT la structure JSON (listes de processus…).
    Les chaînes restent tronquées, les listes/dicts sont bornés en taille."""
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


# ------------------------------------------------------------------ auth
def current_user():
    uid = session.get("user")
    if not uid:
        return None
    row = get_db().execute(
        "SELECT username, role FROM users WHERE username = ?", (uid,)
    ).fetchone()
    return row


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify(error="authentification requise"), 401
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
                return jsonify(error="droits insuffisants"), 403
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _check_csrf():
    token = request.form.get("csrf", "")
    good = session.get("csrf") or ""
    if not token or not good or not secrets.compare_digest(token, good):
        abort(400, description="Jeton CSRF invalide — rechargez la page.")


def _ctx(**extra):
    user = current_user()
    ctx = {
        "username": user["username"] if user else "",
        "role": user["role"] if user else "",
        "heartbeat_hint": HEARTBEAT_HINT,
        "threshold": ONLINE_THRESHOLD,
    }
    ctx.update(extra)
    return ctx


# ------------------------------------------------------------------ routes publiques
@app.route("/api/heartbeat", methods=["POST"])
def api_heartbeat():
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="machine_id invalide"), 400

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
            _clean(data.get("name"), 120) or "PC-inconnu",
            _clean(data.get("os_user"), 80),
            _clean(data.get("os_info"), 120),
            _client_ip(),
            now,
            now,
            started,
        ),
    )
    db.commit()

    # Commandes en attente pour ce PC (demandées depuis le panel).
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
    """Le panel demande au PC d'exécuter une commande (collecte ou action)."""
    token = request.headers.get("X-CSRF-Token", "")
    good = session.get("csrf") or ""
    if not token or not good or not secrets.compare_digest(token, good):
        return jsonify(ok=False, error="jeton CSRF invalide"), 400

    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="identifiant invalide"), 400
    data = request.get_json(silent=True) or {}
    command = str(data.get("command") or "").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="commande inconnue"), 400

    # proc_action porte ses paramètres (PID + action) et reste réservé aux admins.
    params_json = ""
    if command == "proc_action":
        user = current_user()
        if user is None or user["role"] != "admin":
            return jsonify(ok=False, error="action réservée aux administrateurs"), 403
        params = data.get("params")
        if not isinstance(params, dict):
            return jsonify(ok=False, error="paramètres manquants"), 400
        try:
            pid = int(params.get("pid"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="pid invalide"), 400
        if pid <= 0 or pid > 4194304:
            return jsonify(ok=False, error="pid invalide"), 400
        action = str(params.get("action") or "").strip().lower()
        if action not in PROCESS_ACTIONS:
            return jsonify(ok=False, error="action inconnue"), 400
        params_json = json.dumps(
            {"pid": pid, "action": action, "name": _clean(params.get("name"), 120)},
            ensure_ascii=False,
        )
    elif data.get("params"):
        return jsonify(ok=False, error="cette commande ne prend pas de paramètres"), 400

    db = get_db()
    if not db.execute("SELECT 1 FROM machines WHERE machine_id = ?", (mid,)).fetchone():
        return jsonify(ok=False, error="machine introuvable"), 404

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
    """Le panel suit l'avancement de la dernière commande du type demandé."""
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="identifiant invalide"), 400
    command = (request.args.get("command") or "sysinfo").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="commande inconnue"), 400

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
    """Le panel suit une commande précise (ex. : action sur un processus)."""
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="identifiant invalide"), 400
    db = get_db()
    row = db.execute(
        "SELECT * FROM commands WHERE id = ? AND machine_id = ?", (command_id, mid)
    ).fetchone()
    row = _expire_stale(db, row)
    if row is None:
        return jsonify(ok=False, error="commande introuvable"), 404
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
    """Bouton « Oublier » : efface les derniers résultats d'une catégorie."""
    token = request.headers.get("X-CSRF-Token", "")
    good = session.get("csrf") or ""
    if not token or not good or not secrets.compare_digest(token, good):
        return jsonify(ok=False, error="jeton CSRF invalide"), 400
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="identifiant invalide"), 400
    command = (request.args.get("command") or "").strip().lower()
    if command not in COMMANDS:
        return jsonify(ok=False, error="commande inconnue"), 400
    db = get_db()
    cur = db.execute("DELETE FROM commands WHERE machine_id = ? AND command = ?", (mid, command))
    db.commit()
    return jsonify(ok=True, deleted=cur.rowcount)


@app.route("/api/command-result", methods=["POST"])
def api_command_result():
    """Le client renvoie le résultat d'une commande (même modèle ouvert que le heartbeat)."""
    data = request.get_json(silent=True) or {}
    mid = str(data.get("machine_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="machine_id invalide"), 400
    try:
        cid = int(data.get("command_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="command_id invalide"), 400

    db = get_db()
    row = db.execute("SELECT id, machine_id, status FROM commands WHERE id = ?", (cid,)).fetchone()
    if row is None or row["machine_id"] != mid:
        return jsonify(ok=False, error="commande introuvable"), 404
    if row["status"] != "pending":
        return jsonify(ok=False, error="commande déjà traitée"), 409

    if data.get("ok"):
        result = data.get("result")
        if not isinstance(result, dict):
            return jsonify(ok=False, error="résultat invalide"), 400
        clean = _limit_result(result)
        if len(json.dumps(clean, ensure_ascii=False)) > 120_000:
            return jsonify(ok=False, error="résultat trop volumineux"), 400
        db.execute(
            "UPDATE commands SET status = 'done', result = ?, finished_at = ? WHERE id = ?",
            (json.dumps(clean, ensure_ascii=False), time.time(), cid),
        )
    else:
        db.execute(
            "UPDATE commands SET status = 'error', error = ?, finished_at = ? WHERE id = ?",
            (_clean(data.get("error"), 600) or "Erreur inconnue.", time.time(), cid),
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
            flash("Trop de tentatives — réessayez dans %d s." % locked, "error")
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
        flash("Identifiant ou mot de passe incorrect.", "error")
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
@admin_required
def api_machine_delete(machine_id):
    token = request.headers.get("X-CSRF-Token", "")
    good = session.get("csrf") or ""
    if not token or not good or not secrets.compare_digest(token, good):
        return jsonify(ok=False, error="jeton CSRF invalide"), 400
    mid = (machine_id or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f\-]{8,64}", mid):
        return jsonify(ok=False, error="identifiant invalide"), 400
    db = get_db()
    cur = db.execute("DELETE FROM machines WHERE machine_id = ?", (mid,))
    db.execute("DELETE FROM commands WHERE machine_id = ?", (mid,))
    db.commit()
    if cur.rowcount == 0:
        return jsonify(ok=False, error="machine introuvable"), 404
    return jsonify(ok=True)


# ------------------------------------------------------------------ gestion des comptes (admin)
@app.route("/utilisateurs", methods=["GET"])
@admin_required
def users_page():
    rows = get_db().execute(
        "SELECT username, role, created_at FROM users ORDER BY created_at ASC"
    ).fetchall()
    return render_template(
        "users.html",
        active="users",
        users=[dict(r) for r in rows],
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
        flash("Identifiant invalide : 3 à 32 caractères (lettres, chiffres, . _ -).", "error")
    elif len(password) < 6 or len(password) > 128:
        flash("Le mot de passe doit contenir entre 6 et 128 caractères.", "error")
    elif role not in ("admin", "viewer"):
        flash("Rôle invalide.", "error")
    else:
        db = get_db()
        try:
            db.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES(?, ?, ?, ?)",
                (username, generate_password_hash(password), role, time.time()),
            )
            db.commit()
            flash("Compte « %s » créé (%s)." % (username, "admin" if role == "admin" else "lecteur"), "ok")
        except Exception as exc:  # noqa: BLE001
            if not _is_duplicate(exc):
                raise
            db.rollback()
            flash("L'identifiant « %s » existe déjà." % username, "error")
    return redirect(url_for("users_page"))


@app.route("/utilisateurs/motdepasse", methods=["POST"])
@admin_required
def users_password():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    password = request.form.get("password") or ""
    if len(password) < 6 or len(password) > 128:
        flash("Le mot de passe doit contenir entre 6 et 128 caractères.", "error")
    elif not get_db().execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        flash("Compte introuvable.", "error")
    else:
        get_db().execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (generate_password_hash(password), username),
        )
        get_db().commit()
        flash("Mot de passe de « %s » mis à jour." % username, "ok")
    return redirect(url_for("users_page"))


@app.route("/utilisateurs/supprimer", methods=["POST"])
@admin_required
def users_delete():
    _check_csrf()
    username = _clean(request.form.get("username"), 32)
    db = get_db()
    target = db.execute("SELECT username, role FROM users WHERE username = ?", (username,)).fetchone()

    if not target:
        flash("Compte introuvable.", "error")
    elif target["username"] == session.get("user"):
        flash("Vous ne pouvez pas supprimer votre propre compte.", "error")
    elif target["role"] == "admin":
        admins = db.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"]
        if admins <= 1:
            flash("Impossible : c'est le dernier compte admin.", "error")
        else:
            db.execute("DELETE FROM users WHERE username = ?", (username,))
            db.commit()
            flash("Compte « %s » supprimé." % username, "ok")
    else:
        db.execute("DELETE FROM users WHERE username = ?", (username,))
        db.commit()
        flash("Compte « %s » supprimé." % username, "ok")
    return redirect(url_for("users_page"))


# ------------------------------------------------------------------ erreurs propres
@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="Accès réservé aux administrateurs.", **_ctx()), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page introuvable.", **_ctx()), 404


# ------------------------------------------------------------------ démarrage
ensure_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
