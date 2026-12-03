#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================
 MIDNIGHT MONITOR — SERVEUR  (à héberger sur Render)
================================================================
 • reçoit les signaux de vie des clients (client.py) toutes les 10 s
 • sert un panel web protégé par utilisateur + mot de passe
 • aucune dépendance externe : librairie standard Python 3.8+

 Lancement local :   python server.py            → http://localhost:8000
 Lancement Render :  python server.py            (Render fournit $PORT)

 Compte par défaut (DÉMO) : admin / midnight
 En production, définis les variables d'environnement :
     PANEL_USERS="alice:MotDePasseFort,bob:AutreMotDePasse"
     AGENT_KEY="une-longue-cle-secrete"
     SESSION_SECRET="une-autre-longue-cle"
================================================================
"""

import argparse
import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import secrets
import signal
import sqlite3
import sys
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")

# ----------------------------------------------------------------
# Configuration (variables d'environnement Render)
# ----------------------------------------------------------------
def env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


PORT = env_int("PORT", 8000)
HOST = os.environ.get("HOST", "0.0.0.0")
AGENT_KEY = os.environ.get("AGENT_KEY", "midnight-demo-key")
HEARTBEAT_INTERVAL = env_int("HEARTBEAT_INTERVAL", 10)
OFFLINE_AFTER = env_int("OFFLINE_AFTER", max(30, HEARTBEAT_INTERVAL * 3))
SESSION_TTL = env_int("SESSION_TTL_HOURS", 12) * 3600
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
DB_PATH = os.path.join(DATA_DIR, "midnight.db")
USERS_FILE = os.environ.get("USERS_FILE", os.path.join(DATA_DIR, "users.json"))
SECRET_FILE = os.path.join(DATA_DIR, "session.secret")
MAX_BODY = 64 * 1024
HISTORY_LEN = 60

os.makedirs(DATA_DIR, exist_ok=True)
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("midnight")


# ----------------------------------------------------------------
# Utilisateurs du panel — chaque compte est unique
# ----------------------------------------------------------------
PBKDF2_ROUNDS = 200_000


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return {"salt": salt, "hash": digest.hex(), "rounds": PBKDF2_ROUNDS}


def check_password(password, record):
    if not record:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(record["salt"]), int(record.get("rounds", PBKDF2_ROUNDS))
    )
    return hmac.compare_digest(digest.hex(), record["hash"])


def load_users():
    users = {}
    # 1) fichier users.json (mots de passe hachés) — créé par --add-user
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, encoding="utf-8") as fh:
                users.update(json.load(fh))
        except Exception as exc:
            log.error("users.json illisible : %s", exc)
    # 2) variable d'environnement PANEL_USERS="user:pass,user2:pass2"
    raw = os.environ.get("PANEL_USERS", "").strip()
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        name, _, password = chunk.partition(":")
        name, password = name.strip(), password.strip()
        if name and password:
            users[name.lower()] = hash_password(password)
    if not users:
        log.warning("Aucun compte configuré → compte de démonstration admin / midnight")
        log.warning("Définis PANEL_USERS sur Render avant toute mise en production !")
        users["admin"] = hash_password("midnight")
    return users


USERS = load_users()
USERS_MTIME = os.path.getmtime(USERS_FILE) if os.path.exists(USERS_FILE) else 0


def refresh_users():
    """Recharge users.json s'il a changé (après un --add-user par exemple)."""
    global USERS, USERS_MTIME
    try:
        mtime = os.path.getmtime(USERS_FILE) if os.path.exists(USERS_FILE) else 0
        if mtime != USERS_MTIME:
            USERS_MTIME = mtime
            USERS = load_users()
            log.info("comptes rechargés : %s", ", ".join(sorted(USERS)))
    except Exception:
        pass


def session_secret():
    value = os.environ.get("SESSION_SECRET")
    if value:
        return value.encode()
    try:
        if os.path.exists(SECRET_FILE):
            with open(SECRET_FILE, "rb") as fh:
                data = fh.read().strip()
            if data:
                return data
        data = secrets.token_hex(32).encode()
        with open(SECRET_FILE, "wb") as fh:
            fh.write(data)
        return data
    except Exception:
        return secrets.token_hex(32).encode()


SECRET = session_secret()
COOKIE = "mm_session"


def b64e(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(username):
    payload = json.dumps({"u": username, "e": int(time.time()) + SESSION_TTL, "n": secrets.token_hex(4)}).encode()
    body = b64e(payload)
    sig = b64e(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token):
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expected = b64e(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(b64d(body))
    except Exception:
        return None
    if data.get("e", 0) < time.time() or data.get("u") not in USERS:
        return None
    return data["u"]


# ----------------------------------------------------------------
# Mémoire des machines (+ persistance SQLite pour survivre aux
# redémarrages du service Render)
# ----------------------------------------------------------------
class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.agents = {}
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS agents (
                   id TEXT PRIMARY KEY, pc_name TEXT, username TEXT, os TEXT, ip TEXT,
                   interval INTEGER, first_seen REAL, last_seen REAL, online_since REAL,
                   beats INTEGER, manual_offline INTEGER, history TEXT, version TEXT
               )"""
        )
        self.db.commit()
        self._load()

    def _load(self):
        for row in self.db.execute("SELECT * FROM agents"):
            (aid, pc, user, osname, ip, interval, first, last, since, beats, manual, hist, ver) = row
            self.agents[aid] = {
                "id": aid, "pc_name": pc, "username": user or "", "os": osname or "",
                "ip": ip or "", "interval": interval or HEARTBEAT_INTERVAL,
                "first_seen": first, "last_seen": last, "online_since": since or last,
                "beats": beats or 0, "manual_offline": bool(manual),
                "history": json.loads(hist or "[]"), "version": ver or "",
            }
        if self.agents:
            log.info("%d machine(s) restaurée(s) depuis la base", len(self.agents))

    def _save(self, agent):
        self.db.execute(
            """INSERT INTO agents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 pc_name=excluded.pc_name, username=excluded.username, os=excluded.os,
                 ip=excluded.ip, interval=excluded.interval, first_seen=excluded.first_seen,
                 last_seen=excluded.last_seen, online_since=excluded.online_since,
                 beats=excluded.beats, manual_offline=excluded.manual_offline,
                 history=excluded.history, version=excluded.version""",
            (
                agent["id"], agent["pc_name"], agent["username"], agent["os"], agent["ip"],
                agent["interval"], agent["first_seen"], agent["last_seen"], agent["online_since"],
                agent["beats"], int(agent["manual_offline"]), json.dumps(agent["history"]), agent["version"],
            ),
        )
        self.db.commit()

    def heartbeat(self, data, ip):
        now = time.time()
        pc_name = str(data.get("pc_name") or "PC sans nom")[:64]
        username = str(data.get("username") or "")[:64]
        aid = str(data.get("agent_id") or "").strip()[:64]
        if not aid:
            aid = "auto-" + hashlib.sha1(f"{pc_name}|{username}".encode()).hexdigest()[:16]
        try:
            interval = max(2, min(3600, int(data.get("interval") or HEARTBEAT_INTERVAL)))
        except (TypeError, ValueError):
            interval = HEARTBEAT_INTERVAL

        with self.lock:
            agent = self.agents.get(aid)
            is_new = agent is None
            if agent is None:
                agent = {
                    "id": aid, "first_seen": now, "beats": 0,
                    "history": [], "online_since": now,
                }
                self.agents[aid] = agent
            was_offline = agent.get("manual_offline") or (now - agent.get("last_seen", 0) > OFFLINE_AFTER)
            agent.update({
                "pc_name": pc_name, "username": username,
                "os": str(data.get("os") or "")[:80], "ip": ip,
                "interval": interval, "last_seen": now,
                "beats": agent.get("beats", 0) + 1, "manual_offline": False,
                "version": str(data.get("version") or "")[:16],
            })
            if was_offline:
                agent["online_since"] = now
            agent["history"] = (agent.get("history", []) + [now])[-HISTORY_LEN:]
            self._save(agent)
            return agent, is_new

    def mark_offline(self, data):
        aid = str(data.get("agent_id") or "").strip()[:64]
        with self.lock:
            agent = self.agents.get(aid)
            if not agent:
                return None
            agent["manual_offline"] = True
            agent["last_seen"] = time.time()
            self._save(agent)
            return agent

    def delete(self, aid):
        with self.lock:
            if aid not in self.agents:
                return False
            del self.agents[aid]
            self.db.execute("DELETE FROM agents WHERE id=?", (aid,))
            self.db.commit()
            return True

    def snapshot(self):
        now = time.time()
        out = []
        with self.lock:
            for agent in self.agents.values():
                age = max(0.0, now - agent["last_seen"])
                interval = agent["interval"] or HEARTBEAT_INTERVAL
                if agent["manual_offline"] or age > OFFLINE_AFTER:
                    status = "offline"
                elif age > interval * 1.6 + 2:
                    status = "late"
                else:
                    status = "online"
                out.append({
                    "id": agent["id"],
                    "pc_name": agent["pc_name"],
                    "username": agent["username"],
                    "os": agent["os"],
                    "ip": agent["ip"],
                    "version": agent["version"],
                    "interval": interval,
                    "status": status,
                    "last_seen": agent["last_seen"],
                    "age": round(age, 1),
                    "offline_for": round(age, 1) if status == "offline" else 0,
                    "online_since": agent["online_since"],
                    "online_for": round(now - agent["online_since"], 1) if status != "offline" else 0,
                    "first_seen": agent["first_seen"],
                    "beats": agent["beats"],
                    "history": agent["history"][-40:],
                })
        out.sort(key=lambda a: ({"online": 0, "late": 1, "offline": 2}[a["status"]], a["pc_name"].lower()))
        return {
            "now": now,
            "interval": HEARTBEAT_INTERVAL,
            "offline_after": OFFLINE_AFTER,
            "stats": {
                "total": len(out),
                "online": sum(1 for a in out if a["status"] == "online"),
                "late": sum(1 for a in out if a["status"] == "late"),
                "offline": sum(1 for a in out if a["status"] == "offline"),
            },
            "agents": out,
        }


STORE = Store(DB_PATH)

# Anti brute-force sur la page de connexion
LOGIN_ATTEMPTS = defaultdict(lambda: deque(maxlen=20))
LOGIN_LOCK = threading.Lock()


def login_allowed(ip):
    with LOGIN_LOCK:
        attempts = LOGIN_ATTEMPTS[ip]
        cutoff = time.time() - 300
        while attempts and attempts[0] < cutoff:
            attempts.popleft()
        return len(attempts) < 10


def login_failed(ip):
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS[ip].append(time.time())


def login_reset(ip):
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.pop(ip, None)


# ----------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"MidnightMonitor/{VERSION}"
    protocol_version = "HTTP/1.1"
    timeout = 60  # libère les connexions inactives

    # ---------- helpers ----------
    def log_message(self, fmt, *args):  # log maison, plus lisible
        log.debug("%s - %s", self.address_string(), fmt % args)

    def client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()[:45]
        return self.client_address[0][:45]

    def is_https(self):
        return self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def send_body(self, status, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, obj, extra=None):
        headers = {"Cache-Control": "no-store"}
        headers.update(extra or {})
        self.send_body(status, json.dumps(obj), "application/json; charset=utf-8", headers)

    def redirect(self, location):
        self.send_body(302, "", "text/plain; charset=utf-8", {"Location": location})

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return None

    def cookies(self):
        raw = self.headers.get("Cookie", "")
        jar = {}
        for part in raw.split(";"):
            if "=" in part:
                key, _, value = part.partition("=")
                jar[key.strip()] = value.strip()
        return jar

    def current_user(self):
        return read_token(self.cookies().get(COOKIE))

    def agent_authorized(self):
        supplied = self.headers.get("X-Agent-Key", "")
        if not supplied:
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:]
        return hmac.compare_digest(supplied, AGENT_KEY)

    def serve_file(self, name, ctype=None):
        path = os.path.normpath(os.path.join(WEB, name))
        if not path.startswith(WEB) or not os.path.isfile(path):
            return self.json(404, {"error": "introuvable"})
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        with open(path, "rb") as fh:
            body = fh.read()
        cache = "no-store" if ctype.startswith("text/html") else "public, max-age=120"
        self.send_body(200, body, ctype, {"Cache-Control": cache})

    # ---------- routes ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        route = urllib.parse.urlsplit(self.path).path

        if route in ("/healthz", "/health", "/ping"):
            return self.json(200, {"status": "ok", "version": VERSION, "time": time.time()})

        if route == "/":
            if not self.current_user():
                return self.redirect("/login")
            return self.serve_file("index.html")

        if route == "/login":
            if self.current_user():
                return self.redirect("/")
            return self.serve_file("login.html")

        if route == "/favicon.svg":
            return self.serve_file("favicon.svg")

        if route.startswith("/static/"):
            return self.serve_file(route[len("/static/"):])

        if route == "/api/me":
            user = self.current_user()
            if not user:
                return self.json(401, {"error": "non authentifié"})
            return self.json(200, {"user": user})

        if route == "/api/agents":
            user = self.current_user()
            if not user:
                return self.json(401, {"error": "non authentifié"})
            data = STORE.snapshot()
            data["user"] = user
            return self.json(200, data)

        return self.json(404, {"error": "introuvable"})

    def do_POST(self):
        route = urllib.parse.urlsplit(self.path).path

        # ---- agents ----
        if route in ("/api/heartbeat", "/api/offline"):
            if not self.agent_authorized():
                return self.json(401, {"error": "clé d'agent invalide"})
            data = self.read_json()
            if not isinstance(data, dict):
                return self.json(400, {"error": "JSON attendu"})
            if route == "/api/heartbeat":
                agent, is_new = STORE.heartbeat(data, self.client_ip())
                if is_new:
                    log.info("nouvelle machine : %s (%s)", agent["pc_name"], agent["username"] or "sans utilisateur")
                return self.json(200, {
                    "ok": True, "server_time": time.time(),
                    "interval": agent["interval"], "offline_after": OFFLINE_AFTER,
                })
            agent = STORE.mark_offline(data)
            if agent:
                log.info("déconnexion annoncée : %s", agent["pc_name"])
            return self.json(200, {"ok": True})

        # ---- panel ----
        if route == "/api/login":
            ip = self.client_ip()
            refresh_users()
            if not login_allowed(ip):
                return self.json(429, {"error": "Trop de tentatives. Réessaie dans 5 minutes."})
            data = self.read_json() or {}
            username = str(data.get("username", "")).strip().lower()[:64]
            password = str(data.get("password", ""))[:256]
            record = USERS.get(username)
            if not record or not check_password(password, record):
                login_failed(ip)
                log.warning("échec de connexion pour « %s » depuis %s", username or "?", ip)
                return self.json(401, {"error": "Identifiant ou mot de passe incorrect."})
            login_reset(ip)
            flags = "Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % SESSION_TTL
            if self.is_https():
                flags += "; Secure"
            log.info("connexion de « %s » depuis %s", username, ip)
            return self.json(200, {"ok": True, "user": username}, {"Set-Cookie": f"{COOKIE}={make_token(username)}; {flags}"})

        if route == "/api/logout":
            flags = "Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            if self.is_https():
                flags += "; Secure"
            return self.json(200, {"ok": True}, {"Set-Cookie": f"{COOKIE}=; {flags}"})

        return self.json(404, {"error": "introuvable"})

    def do_DELETE(self):
        route = urllib.parse.urlsplit(self.path).path
        if not self.current_user():
            return self.json(401, {"error": "non authentifié"})
        if route.startswith("/api/agents/"):
            aid = urllib.parse.unquote(route[len("/api/agents/"):])
            if STORE.delete(aid):
                log.info("machine supprimée du panel : %s", aid)
                return self.json(200, {"ok": True})
            return self.json(404, {"error": "machine inconnue"})
        return self.json(404, {"error": "introuvable"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ----------------------------------------------------------------
# Petite CLI de gestion des comptes
# ----------------------------------------------------------------
def cli_users(argv):
    import getpass

    parser = argparse.ArgumentParser(prog="server.py", description="Midnight Monitor — serveur")
    parser.add_argument("--add-user", metavar="NOM", help="crée/met à jour un compte du panel")
    parser.add_argument("--del-user", metavar="NOM", help="supprime un compte du panel")
    parser.add_argument("--list-users", action="store_true", help="liste les comptes du fichier users.json")
    args = parser.parse_args(argv)

    if args.list_users:
        data = {}
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        print("Comptes (users.json) :", ", ".join(sorted(data)) or "(aucun)")
        print("Comptes (PANEL_USERS) :", ", ".join(sorted(USERS)) or "(aucun)")
        return 0

    if args.add_user or args.del_user:
        data = {}
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        if args.del_user:
            name = args.del_user.strip().lower()
            if data.pop(name, None) is None:
                print(f"Compte « {name} » absent de users.json")
                return 1
            print(f"Compte « {name} » supprimé.")
        else:
            name = args.add_user.strip().lower()
            pwd = getpass.getpass(f"Mot de passe pour {name} : ")
            if len(pwd) < 6:
                print("Mot de passe trop court (6 caractères minimum).")
                return 1
            if pwd != getpass.getpass("Confirme le mot de passe : "):
                print("Les mots de passe ne correspondent pas.")
                return 1
            data[name] = hash_password(pwd)
            print(f"Compte « {name} » enregistré.")
        with open(USERS_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.chmod(USERS_FILE, 0o600)
        print(f"→ {USERS_FILE}")
        return 0
    return None


def main():
    if len(sys.argv) > 1:
        code = cli_users(sys.argv[1:])
        if code is not None:
            return code

    log.info("Midnight Monitor v%s — panel sur http://%s:%d", VERSION, HOST, PORT)
    log.info("heartbeat attendu toutes les %ds · hors ligne après %ds", HEARTBEAT_INTERVAL, OFFLINE_AFTER)
    log.info("comptes du panel : %s", ", ".join(sorted(USERS)))
    if AGENT_KEY == "midnight-demo-key":
        log.warning("AGENT_KEY est la clé de démonstration — change-la sur Render.")

    httpd = Server((HOST, PORT), Handler)

    def shutdown(signum, frame):
        log.info("arrêt du serveur…")
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        httpd.serve_forever(poll_interval=0.4)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
