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
| `requirements.txt` | Dépendances du serveur (Flask + gunicorn) |
| `render.yaml` | Blueprint Render : déploiement + disque persistant en un clic |

> `client.py` (le programme à lancer sur chaque PC) est distribué **séparément**,
> dans le paquet complet : il n'a pas besoin d'être dans ce dépôt GitHub.

---

## 1. Déployer le serveur sur Render

### Option A — Blueprint (recommandé)

1. Pousse ce dossier dans un **dépôt GitHub** (privé de préférence).
2. Sur [render.com](https://dashboard.render.com) : **New +** → **Blueprint** → choisis le dépôt.
3. Render lit `render.yaml` et te demande juste une valeur : **`ADMIN_PASSWORD`**
   (le mot de passe du compte admin initial). Valide : c'est déployé.
4. Le disque persistant de 1 Go (`/data`) conserve la base SQLite entre les redémarrages.
   Il nécessite l'offre **Starter** (payante). Sans disque, l'app fonctionne quand même,
   mais la base repasse à côté du code (perdue au redéploiement).

### Option B — Manuel

1. **New +** → **Web Service** → connecte ton dépôt.
2. Runtime **Python**, build : `pip install -r requirements.txt`,
   commande de démarrage : `gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT`
3. Ajoute les variables d'environnement (voir tableau plus bas).
4. Onglet **Disks** : crée un disque monté sur `/data` (1 Go suffit largement).

### Variables d'environnement

| Variable | Obligatoire ? | Rôle |
| --- | --- | --- |
| `SECRET_KEY` | oui | Clé des sessions (utilise *generateValue* sur Render) |
| `ADMIN_USERNAME` | non | Identifiant admin initial (défaut : `admin`) |
| `ADMIN_PASSWORD` | conseillé | Mot de passe admin initial ; s'il est absent, un mot de passe fort est **généré et affiché une fois dans les logs** Render |
| `SENTINEL_ONLINE_THRESHOLD` | non | Secondes sans signal avant « Hors ligne » (défaut : `30`) |
| `SENTINEL_HEARTBEAT_HINT` | non | Intervalle annoncé dans l'interface (défaut : `10`) |

> Le compte admin est créé **au premier démarrage uniquement**. Ensuite, crée et gère
> tous les comptes depuis l'onglet **Utilisateurs** du panel (rôles admin / lecteur).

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

### Conservation des données

Les machines (y compris hors ligne) et les comptes sont stockés dans une base SQLite.
Elle n'est conservée après un redémarrage **que si elle se trouve sur le disque persistant** :

- Au démarrage, les logs affichent `base de donnees : /data/sentinel.db (persistante)`.
- S'ils affichent `TEMPORAIRE`, le disque n'est pas monté : les données sont perdues à chaque
  redémarrage ou redéploiement, et le panel affiche un bandeau d'avertissement.
- Solution sur Render : offre **Starter** + disque monté sur `/data` (déjà prévu dans `render.yaml`),
  ou variable `SENTINEL_DB_PATH` vers un chemin situé sur un volume persistant.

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
