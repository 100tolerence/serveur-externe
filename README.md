# Sentinel — supervision de parc PC

**Sentinel** surveille tes machines : un petit script console (`client.py`) envoie un
*signal de vie* toutes les **10 secondes** à ton serveur Render, et un **panel web**
(protégé par identifiant + mot de passe) affiche chaque PC :

- nom du PC
- utilisateur de session (si il y en a un)
- statut **En ligne / Hors ligne** (seuil : 30 s sans signal)
- temps de déconnexion en direct
- IP publique, système d'exploitation, date du dernier signal, temps d'activité du script

---

## Contenu du dossier

| Fichier | Rôle |
| --- | --- |
| `server.py` | Serveur Flask : reçoit les heartbeats et sert le panel web |
| `templates/` + `static/` | Interface du panel (tableau de bord sobre, sans dépendance externe) |
| `requirements.txt` | Dépendances du serveur (Flask, gunicorn, psycopg) |
| `render.yaml` | Blueprint Render : déploiement sur l'offre gratuite en un clic |

> `client.py` (le programme à lancer sur chaque PC) est distribué **séparément**,
> dans le paquet complet : il n'a pas besoin d'être dans ce dépôt GitHub.

---

## 1. Déployer le serveur sur Render (offre gratuite)

L'offre gratuite de Render n'a pas de disque : tout ce qui est écrit sur le serveur est
effacé à chaque redémarrage. Les données (machines, comptes) sont donc stockées dans une
**base PostgreSQL gratuite externe**. Sentinel s'y connecte via la variable `DATABASE_URL`.

### Étape 1 — Créer la base gratuite (Neon, ~2 minutes)

1. Crée un compte sur [neon.tech](https://neon.tech) → **Create project** (région Europe).
2. Sur le tableau de bord, copie la **Connection string** (format `postgresql://utilisateur:motdepasse@hôte/base?sslmode=require`).

> [Supabase](https://supabase.com) fonctionne aussi : *Project Settings → Database → Connection string*.

### Étape 2 — Déployer sur Render

**Option A — Blueprint (recommandé)**

1. Pousse ce dossier dans un **dépôt GitHub** (privé de préférence).
2. Sur [render.com](https://dashboard.render.com) : **New +** → **Blueprint** → choisis le dépôt.
3. Render demande deux valeurs : **`ADMIN_PASSWORD`** (mot de passe du compte admin initial)
   et **`DATABASE_URL`** (la chaîne copiée à l'étape 1). Valide.

**Option B — Manuel**

1. **New +** → **Web Service** → connecte ton dépôt, offre **Free**.
2. Runtime **Python**, build : `pip install -r requirements.txt`,
   commande de démarrage : `gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT`
3. Ajoute les variables d'environnement (tableau ci-dessous), dont `DATABASE_URL`.

### Vérifier que les données sont bien conservées

Dans les **Logs** Render, au démarrage, tu dois voir :
`base de donnees : PostgreSQL (DATABASE_URL) (persistante)`.
Si tu vois `TEMPORAIRE`, `DATABASE_URL` est absente ou mal saisie ; le panel affiche aussi un bandeau jaune.

### Variables d'environnement

| Variable | Obligatoire ? | Rôle |
| --- | --- | --- |
| `DATABASE_URL` | **oui sur l'offre gratuite** | URL de la base PostgreSQL (Neon, Supabase…) |
| `SECRET_KEY` | oui | Clé des sessions (utilise *generateValue* sur Render) |
| `ADMIN_USERNAME` | non | Identifiant admin initial (défaut : `admin`) |
| `ADMIN_PASSWORD` | conseillé | Mot de passe admin initial ; s'il est absent, un mot de passe fort est **généré et affiché une fois dans les logs** Render |
| `SENTINEL_ONLINE_THRESHOLD` | non | Secondes sans signal avant « Hors ligne » (défaut : `30`) |
| `SENTINEL_HEARTBEAT_HINT` | non | Intervalle annoncé dans l'interface (défaut : `10`) |
| `SENTINEL_DB_PATH` / `SENTINEL_DATA_DIR` | non | Sans `DATABASE_URL` : base SQLite sur un disque persistant (offre payante, disque sur `/data`) |

> Le compte admin est créé **au premier démarrage uniquement**. Ensuite, crée et gère
> tous les comptes depuis l'onglet **Utilisateurs** du panel (rôles admin / lecteur).

### À savoir sur l'offre gratuite

- Render met le service **en veille après 15 minutes sans requête**. Tant qu'au moins un PC
  envoie son signal (toutes les 10 s), le serveur reste éveillé. Si tous les PC sont éteints,
  il s'endort, puis se réveille (~1 minute) à la première visite ou au premier signal.
  Aucune donnée n'est perdue : tout est dans la base externe.
- Les bases gratuites Neon/Supabase peuvent se mettre en pause quand elles ne sont pas utilisées ;
  elles redémarrent automatiquement à la première connexion (quelques secondes).

---

## 2. Connecter un PC

1. Copie `client.py` sur le PC (rien d'autre à installer : il n'utilise que la
   bibliothèque standard Python 3.8+).
2. Ouvre le fichier et renseigne en haut :
   ```python
   SERVER_URL = "https://ton-app.onrender.com"   # l'URL de ton service Render
   HEARTBEAT_INTERVAL = 10                        # secondes
   PC_NAME = ""                                   # "" = nom de la machine auto
   ```
3. Lance :
   ```
   python client.py
   ```
4. La console affiche un récap (PC, utilisateur, système, serveur) puis un log par
   signal envoyé. Chaque PC reçoit un identifiant unique et stable stocké dans
   `~/.sentinel_machine_id` : il apparaît automatiquement dans le panel au premier signal.
   **Tu peux copier le même `client.py` sur autant de PC que tu veux** : chaque
   machine reste distinguée par son identifiant, même si deux PC portent le même
   nom. Dans ce cas, personnalise le nom affiché :
   ```
   python client.py -n "BUREAU-01"          # nom personnalisé
   python client.py -n "SALON" -i 15        # + intervalle de 15 s
   python client.py -u https://monapp.onrender.com   # URL en option
   ```

### Lancer en arrière-plan (optionnel)

- **Windows** : planificateur de tâches → « Démarrer un programme » →
  `python.exe` avec l'argument `C:\chemin\client.py` (déclencheur : à l'ouverture de session).
- **Linux (systemd)** :
  ```ini
  # /etc/systemd/system/sentinel.service
  [Unit]
  Description=Sentinel heartbeat
  After=network-online.target

  [Service]
  ExecStart=/usr/bin/python3 /opt/sentinel/client.py
  Restart=always

  [Install]
  WantedBy=multi-user.target
  ```
  puis : `sudo systemctl enable --now sentinel`

---

## 3. Utiliser le panel

- Ouvre l'URL Render (`https://ton-app.onrender.com`) → connexion → **Machines**.
- Le titre de l'onglet affiche `(en ligne / total)` en continu ; le panel se
  rafraîchit toutes les **5 s**, les compteurs défilent à la **seconde**.
- Tableau des machines avec recherche (nom, utilisateur, IP, système) et filtres **Tous / En ligne / Hors ligne**.
- **Supprimer une machine** (admin) : icône corbeille en fin de ligne. Si le script tourne encore
  sur ce PC, il réapparaîtra à son prochain signal : arrêtez-le d'abord.
- Onglet **Utilisateurs** (admin uniquement) : créer un compte, changer un mot de
  passe, supprimer un compte. Un **lecteur** consulte, un **admin** gère.

## Sécurité incluse

- Mots de passe hachés (PBKDF2 via Werkzeug), sessions cookies `HttpOnly` + `SameSite=Lax`
  (et `Secure` sur Render, qui sert du HTTPS automatiquement).
- Protection anti brute-force sur le login (6 essais puis 60 s de blocage par IP).
- Jetons CSRF sur toutes les actions de gestion des comptes.
- Le panel et l'API des machines sont **jamais accessibles sans connexion** ;
  seul `POST /api/heartbeat` est public (c'est son rôle).
