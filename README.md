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
| `persist.py` | Sauvegarde / restauration automatique des données dans un dépôt GitHub privé |
| `requirements.txt` | Dépendances du serveur (Flask, gunicorn) |
| `render.yaml` | Blueprint Render : déploiement sur l'offre gratuite en un clic |

> `client.py` (le programme à lancer sur chaque PC) est distribué **séparément**,
> dans le paquet complet : il n'a pas besoin d'être dans ce dépôt GitHub.

---

## 1. Déployer le serveur sur Render (offre gratuite)

L'offre gratuite de Render n'a pas de disque persistant : tout ce qui est écrit sur le serveur
est effacé à chaque redémarrage. Les données (machines, comptes) sont donc sauvegardées
automatiquement dans un **dépôt GitHub privé** (gratuit, sans base de données).

### Étape 1 — Créer le stockage gratuit des données (GitHub, ~2 minutes)

Pas de base de données : Sentinel garde ses données dans un fichier sur disque **et** en
envoie une copie JSON dans un dépôt GitHub privé, restaurée automatiquement après chaque
redémarrage.

1. Sur GitHub, crée un **nouveau dépôt privé vide**, par exemple `sentinel-data`
   (⚠️ **différent** du dépôt du code, sinon chaque sauvegarde redéploierait Render en boucle).
   Coche *Add a README* pour que la branche `main` existe.
2. **Settings → Developer settings → Personal access tokens → Fine-grained tokens →
   Generate new token** : *Repository access* → **Only select repositories** → `sentinel-data` ;
   *Permissions → Repository permissions → **Contents : Read and write***. Copie le jeton.

### Étape 2 — Déployer sur Render

**Option A — Blueprint (recommandé)**

1. Pousse ce dossier dans un **dépôt GitHub** (privé de préférence).
2. Sur [render.com](https://dashboard.render.com) : **New +** → **Blueprint** → choisis le dépôt.
3. Render demande trois valeurs : **`ADMIN_PASSWORD`** (mot de passe du compte admin initial),
   **`SENTINEL_SYNC_REPO`** (`ton-pseudo/sentinel-data`) et **`SENTINEL_SYNC_TOKEN`** (le jeton). Valide.

**Option B — Manuel**

1. **New +** → **Web Service** → connecte ton dépôt, offre **Free**.
2. Runtime **Python**, build : `pip install -r requirements.txt`,
   commande de démarrage : `gunicorn server:app --workers 1 --threads 8 --timeout 90 --bind 0.0.0.0:$PORT`
3. Ajoute les variables d'environnement (tableau ci-dessous), dont `SENTINEL_SYNC_REPO` et `SENTINEL_SYNC_TOKEN`.

### Vérifier que les données sont bien conservées

Dans les **Logs** Render, au démarrage, tu dois voir `snapshot GitHub ACTIF`, puis
`aucun snapshot (premier demarrage)` la toute première fois et `donnees restaurees` ensuite.
Un fichier `sentinel-data.json` apparaît dans ton dépôt de données. Si tu vois
`donnees PERDUES au redemarrage`, les variables `SENTINEL_SYNC_*` sont absentes ; le panel affiche aussi un bandeau jaune.

### Variables d'environnement

| Variable | Obligatoire ? | Rôle |
| --- | --- | --- |
| `SENTINEL_SYNC_REPO` | **oui sur l'offre gratuite** | Dépôt GitHub privé des données (`utilisateur/depot`) |
| `SENTINEL_SYNC_TOKEN` | **oui sur l'offre gratuite** | Jeton GitHub avec accès *Contents : read/write* à ce dépôt uniquement |
| `SENTINEL_SYNC_BRANCH` | non | Branche du dépôt de données (défaut : `main`) |
| `SENTINEL_SYNC_PATH` | non | Nom du fichier de sauvegarde (défaut : `sentinel-data.json`) |
| `SENTINEL_SYNC_INTERVAL` | non | Secondes entre deux sauvegardes des simples signaux de vie (défaut : `900`) |
| `SECRET_KEY` | oui | Clé des sessions (utilise *generateValue* sur Render) |
| `ADMIN_USERNAME` | non | Identifiant admin initial (défaut : `admin`) |
| `ADMIN_PASSWORD` | conseillé | Mot de passe admin initial ; s'il est absent, un mot de passe fort est **généré et affiché une fois dans les logs** Render |
| `SENTINEL_ONLINE_THRESHOLD` | non | Secondes sans signal avant « Hors ligne » (défaut : `30`) |
| `SENTINEL_HEARTBEAT_HINT` | non | Intervalle annoncé dans l'interface (défaut : `10`) |
| `SENTINEL_DB_PATH` / `SENTINEL_DATA_DIR` | non | Chemin du fichier SQLite ; utile seulement avec un disque persistant Render (payant, sur `/data`) |

> Le compte admin est créé **au premier démarrage uniquement**. Ensuite, crée et gère
> tous les comptes depuis l'onglet **Utilisateurs** du panel (rôles admin / lecteur).

### Quand la sauvegarde est-elle faite ?

- **Dans les ~5 secondes** : nouvelle machine, machine supprimée, compte créé / modifié / supprimé.
- **Toutes les 15 minutes** (si des signaux ont été reçus) : mise à jour des dates de dernier signal.
- **À l'arrêt propre** du serveur (redéploiement, mise en veille) : sauvegarde finale.
- Si GitHub est injoignable au démarrage, le serveur **refuse de démarrer** plutôt que de
  repartir à vide et d'écraser tes données ; Render réessaie tout seul.
- Limite : un crash brutal peut perdre au plus les dernières minutes de « dernier signal »
  (jamais les comptes ni la liste des machines, sauvegardés immédiatement).

### À savoir sur l'offre gratuite

- Render met le service **en veille après 15 minutes sans requête**. Tant qu'au moins un PC
  envoie son signal (toutes les 10 s), le serveur reste éveillé. Si tous les PC sont éteints,
  il s'endort, puis se réveille (~1 minute) à la première visite ou au premier signal.
  Aucune donnée n'est perdue : elle est restaurée depuis GitHub au réveil.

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
