# -*- coding: utf-8 -*-
"""
Sentinel — persistance gratuite sans base de données.

Sur l'offre gratuite de Render, le disque est effacé à chaque redémarrage. Ce module
sauvegarde donc un *snapshot JSON* (comptes + machines) dans un dépôt GitHub privé,
via l'API « contents » (aucune dépendance, uniquement la bibliothèque standard), et le
restaure automatiquement au démarrage quand le disque local est vide.

  * changement important (nouvelle machine, machine supprimée, compte créé / modifié /
    supprimé) -> sauvegarde dans les ~5 secondes ;
  * simples signaux de vie (last_seen) -> sauvegarde au plus toutes les
    SENTINEL_SYNC_INTERVAL secondes (défaut 900 = 15 min) ;
  * arrêt propre du serveur -> sauvegarde finale.

IMPORTANT : utiliser un dépôt DÉDIÉ (pas celui du code), sinon chaque sauvegarde
déclencherait un redéploiement automatique de Render.
"""

import atexit
import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"


class SyncError(RuntimeError):
    pass


class SnapshotSync:
    def __init__(self, connect, repo, token, branch="main",
                 path="sentinel-data.json", interval=900, debounce=5):
        self.connect = connect              # fonction -> connexion SQLite
        self.repo = (repo or "").strip().strip("/")
        self.token = (token or "").strip()
        self.branch = (branch or "main").strip()
        self.path = (path or "sentinel-data.json").strip().lstrip("/")
        self.interval = max(30, int(interval))
        self.debounce = debounce
        self.enabled = bool(self.repo and self.token)

        self._sha = None                    # sha du fichier distant (requis par GitHub pour modifier)
        self._last_hash = None              # empreinte du dernier contenu envoyé / restauré
        self._hard = False                  # changement important en attente
        self._soft = False                  # simples signaux de vie en attente
        self._lock = threading.Lock()       # protège les drapeaux
        self._push_lock = threading.Lock()  # un seul envoi à la fois
        self._wake = threading.Event()
        self._thread = None

    # ------------------------------------------------------------ API GitHub
    def _request(self, method, url, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "sentinel-snapshot",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b"{}")
            except ValueError:
                payload = {}
            return exc.code, payload
        except (urllib.error.URLError, OSError) as exc:
            raise SyncError("GitHub injoignable : %s" % exc)

    def _file_url(self):
        return "%s/repos/%s/contents/%s" % (API, self.repo, urllib.parse.quote(self.path))

    # ------------------------------------------------------------ snapshot
    def _build(self):
        conn = self.connect()
        try:
            users = [dict(r) for r in conn.execute(
                "SELECT username, password_hash, role, created_at FROM users ORDER BY username")]
            machines = [dict(r) for r in conn.execute(
                "SELECT machine_id, name, os_user, os_info, ip, first_seen, last_seen, "
                "client_started_at FROM machines ORDER BY machine_id")]
        finally:
            conn.close()
        return {"version": 1, "users": users, "machines": machines}

    @staticmethod
    def _digest(snapshot):
        return hashlib.sha256(
            json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest()

    # ------------------------------------------------------------ restauration
    def fetch(self):
        """Retourne le snapshot distant, ou None si le fichier n'existe pas encore."""
        status, data = self._request("GET", self._file_url() + "?ref=" + urllib.parse.quote(self.branch))
        if status == 200 and data.get("content") is not None:
            self._sha = data.get("sha")
            raw = base64.b64decode(data["content"])
            return json.loads(raw.decode("utf-8")) if raw.strip() else None
        if status == 404:
            # 404 = fichier absent OU dépôt inaccessible : on vérifie pour ne jamais confondre.
            rstatus, _ = self._request("GET", "%s/repos/%s" % (API, self.repo))
            if rstatus == 200:
                self._sha = None
                return None
            raise SyncError("dépôt « %s » introuvable ou jeton sans accès (HTTP %s)" % (self.repo, rstatus))
        raise SyncError("lecture du snapshot impossible (HTTP %s : %s)" % (status, data.get("message", "")))

    def restore(self):
        """Remplit la base locale avec le snapshot distant. Retourne True si restauré."""
        snap = self.fetch()
        if not snap:
            return False
        conn = self.connect()
        try:
            for u in snap.get("users", []):
                conn.execute(
                    "INSERT OR REPLACE INTO users(username, password_hash, role, created_at) VALUES(?,?,?,?)",
                    (u["username"], u["password_hash"], u.get("role", "viewer"), u.get("created_at", time.time())))
            for m in snap.get("machines", []):
                conn.execute(
                    "INSERT OR REPLACE INTO machines(machine_id, name, os_user, os_info, ip, "
                    "first_seen, last_seen, client_started_at) VALUES(?,?,?,?,?,?,?,?)",
                    (m["machine_id"], m.get("name", ""), m.get("os_user", ""), m.get("os_info", ""),
                     m.get("ip", ""), m.get("first_seen", 0), m.get("last_seen", 0),
                     m.get("client_started_at", 0)))
            conn.commit()
        finally:
            conn.close()
        self._last_hash = self._digest(self._build())
        return True

    # ------------------------------------------------------------ envoi
    def push(self):
        """Envoie le snapshot s'il a changé. Retourne True si envoyé."""
        with self._push_lock:
            snap = self._build()
            digest = self._digest(snap)
            if digest == self._last_hash:
                return False
            snap["saved_at"] = time.time()
            content = base64.b64encode(
                json.dumps(snap, indent=1, sort_keys=True).encode("utf-8")).decode("ascii")
            for attempt in (1, 2):
                body = {"message": "sentinel: snapshot", "content": content, "branch": self.branch}
                if self._sha:
                    body["sha"] = self._sha
                status, data = self._request("PUT", self._file_url(), body)
                if status in (200, 201):
                    self._sha = (data.get("content") or {}).get("sha")
                    self._last_hash = digest
                    return True
                if status in (409, 422) and attempt == 1:
                    self.fetch()          # sha périmé : on le récupère et on réessaie
                    continue
                raise SyncError("envoi du snapshot impossible (HTTP %s : %s)" % (status, data.get("message", "")))
        return False

    # ------------------------------------------------------------ planification
    def mark(self, hard=True):
        """hard=True : changement important (envoi rapide). hard=False : simple signal de vie."""
        if not self.enabled:
            return
        with self._lock:
            if hard:
                self._hard = True
            else:
                self._soft = True
        if hard:
            self._wake.set()

    def _take(self):
        with self._lock:
            pending = self._hard or self._soft
            self._hard = self._soft = False
        return pending

    def _run(self):
        while True:
            woke = self._wake.wait(self.interval)
            if woke:
                time.sleep(self.debounce)   # regroupe les changements rapprochés
                self._wake.clear()
            if not self._take():
                continue
            try:
                if self.push():
                    print("[sentinel] snapshot GitHub sauvegarde", flush=True)
            except Exception as exc:        # noqa: BLE001
                print("[sentinel] sauvegarde GitHub echouee : %s (nouvel essai plus tard)" % exc, flush=True)
                with self._lock:
                    self._soft = True

    def flush(self):
        """Sauvegarde finale (arrêt du serveur)."""
        if not self.enabled:
            return
        try:
            self.push()
        except Exception as exc:            # noqa: BLE001
            print("[sentinel] sauvegarde finale echouee : %s" % exc, flush=True)

    def start(self):
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="sentinel-sync", daemon=True)
        self._thread.start()
        atexit.register(self.flush)
