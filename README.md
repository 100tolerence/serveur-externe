# 🌙 Midnight Monitor

Supervision de parc informatique, minimaliste et jolie.

- **`server.py` + `web/`** (ce dépôt) — serveur à héberger sur **Render**. Il reçoit les signaux de vie, mémorise les machines et sert le panel web protégé par mot de passe.
- **`client.py`** (fichier unique, à côté du dossier `github/`) — à copier sur chaque PC. Il envoie un **signal de vie toutes les 10 s**.

> **Zéro dépendance.** Tout est écrit avec la librairie standard de Python 3.8+ : rien à installer, ni sur le serveur, ni sur les PC clients.

---

## 1. Organisation du projet

```
serveur-externe/
├── github/              ← TOUT son contenu va sur GitHub (c'est ce dépôt)
│   ├── server.py        ← serveur lancé par Render
│   ├── web/
│   │   ├── login.html   ← page de connexion
│   │   ├── index.html   ← panel
│   │   ├── style.css    ← thème midnight
│   │   ├── app.js       ← temps réel
│   │   └── favicon.svg
│   ├── requirements.txt ← vide : aucune dépendance
│   ├── render.yaml      ← blueprint Render
│   ├── README.md
│   └── .gitignore
└── client.py            ← fichier UNIQUE lancé sur les PC (1 ou 100, même fichier)
```

`data/` (base SQLite, comptes, secret de session) est créé automatiquement au premier lancement du serveur. Il n'est pas versionné.

---

## 2. Ce que montre le panel

| Information | Détail |
|---|---|
| Nom du PC | nom de la machine (ou nom personnalisé) |
| Utilisateur | session détectée automatiquement, ou « aucun » |
| État | **En ligne** / **En retard** (1 battement manqué) / **Hors ligne** |
| Durée | « Hors ligne depuis 4 min 12 s », compteur qui tourne en direct |
| Bonus | système, adresse IP, historique des 4 dernières minutes de battements, recherche, filtres, notifications |

Le serveur déclare une machine **hors ligne après 30 s de silence** (3 battements manqués). Le panel interroge le serveur **toutes les 2 s** et les compteurs avancent chaque seconde.

---

## 3. Test en local (2 minutes)

```bash
# terminal 1 — le serveur (dans github/)
python server.py
# → http://localhost:8000   compte de démo : admin / midnight

# terminal 2 — un client (dans serveur-externe/)
python client.py -s http://localhost:8000 -k midnight-demo-key
```

---

## 4. Mise en ligne sur Render

### a) Le serveur

1. Pousse **le contenu du dossier `github/`** à la racine d'un dépôt GitHub/GitLab.
2. Render → **New +** → **Web Service** → choisis le dépôt.
3. Réglages :
   - **Runtime** : `Python 3`
   - **Build Command** : `pip install -r requirements.txt`
   - **Start Command** : `python server.py`
   - **Health Check Path** : `/healthz`
4. Onglet **Environment**, ajoute :

| Variable | Valeur | Rôle |
|---|---|---|
| `AGENT_KEY` | une longue clé secrète | clé partagée avec les clients |
| `PANEL_USERS` | `alice:MotDePasseFort,bob:AutreMotDePasse` | comptes du panel, uniques |
| `SESSION_SECRET` | une autre chaîne aléatoire | signature des cookies |
| `HEARTBEAT_INTERVAL` | `10` | cadence attendue (secondes) |
| `OFFLINE_AFTER` | `30` | silence avant « hors ligne » |
| `SESSION_TTL_HOURS` | `12` | durée d'une session (optionnel) |
| `DATA_DIR` | `./data` | dossier de persistance (optionnel) |

5. **Deploy**. Ton panel est sur `https://ton-service.onrender.com`.

> Le fichier `render.yaml` fait la même chose automatiquement via **New + → Blueprint**.

### b) Les clients

Ouvre `client.py` et remplis les deux constantes en haut du fichier :

```python
SERVER_URL = "https://ton-service.onrender.com"   # ton URL Render
AGENT_KEY  = "la-meme-cle-que-sur-Render"         # variable AGENT_KEY
```

Puis, sur chaque PC :

```bash
python client.py
```

C'est tout. Le PC apparaît dans le panel en moins de 10 secondes.

---

## 5. Un seul fichier pour tous les PC

`client.py` est conçu pour être distribué tel quel :

- **Aucune collision d'identité** : chaque machine génère son propre identifiant, rangé dans son dossier utilisateur (`%LOCALAPPDATA%\MidnightMonitor` sur Windows, `~/.config/midnight-monitor` sur Linux, `~/Library/Application Support/MidnightMonitor` sur macOS). 10 PC qui lancent le même fichier = 10 fiches distinctes.
- **Rien n'est écrit à côté du script** : tu peux le poser sur une clé USB ou un partage réseau en lecture seule et le lancer depuis là sur tous les postes. Si le dossier utilisateur n'est pas inscriptible, l'identité est calculée depuis une empreinte matérielle — elle reste stable au lancement suivant.
- **Fiche stable** : un PC relancé demain, ou qui change d'IP, garde la même fiche (pas de doublon).
- **Coupures réseau** : nouvel essai avec délai progressif (10 s → 20 s → 40 s… plafonné à 60 s), puis retour à la cadence normale.
- **Arrêt propre** : `Ctrl+C`, `SIGTERM` (systemd, planificateur) → le serveur est prévenu et bascule la fiche en « hors ligne » immédiatement.

### Options

```bash
python client.py                                  # config du fichier
python client.py -s https://xxx.onrender.com -k MA_CLE
python client.py -n POSTE-ACCUEIL -u marie        # nom + utilisateur forcés
python client.py -n POSTE-ACCUEIL -u marie --save # mémorise → ensuite juste "python client.py"
python client.py --once                           # un seul signal (test de connexion)
python client.py --quiet                          # n'affiche que les erreurs
python client.py --help
```

| Réglage | Sources (priorité décroissante) |
|---|---|
| URL serveur | `--server` › `MM_SERVER` › config JSON › `SERVER_URL` du fichier |
| Clé | `--key` › `MM_AGENT_KEY` › config JSON › `AGENT_KEY` |
| Nom du PC | `--name` › `MM_PC_NAME` › config JSON › `PC_NAME` › nom machine |
| Utilisateur | `--user` › `MM_USERNAME` › config JSON › `USERNAME` › session détectée |
| Intervalle | `--interval` › `MM_INTERVAL` › config JSON › `HEARTBEAT_INTERVAL` |

Config JSON lue dans cet ordre : `--config <fichier>`, puis le dossier utilisateur, puis `client.config.json` posé à côté du script (lu uniquement, jamais modifié).

**Lancement au démarrage** : Planificateur de tâches Windows avec `pythonw.exe client.py --quiet`, ou unité `systemd` / `cron @reboot` sur Linux et macOS.

---

## 6. Comptes du panel

Chaque compte est unique (identifiant + mot de passe). Deux façons de les gérer :

**Variable d'environnement** (recommandé sur Render) :
```
PANEL_USERS=alice:MotDePasseFort,bob:AutreMotDePasse
```

**Fichier local haché** (PBKDF2-SHA256, 200 000 itérations) :
```bash
python server.py --add-user alice     # demande le mot de passe
python server.py --list-users
python server.py --del-user bob
```
Le fichier est relu à chaud : pas besoin de redémarrer le serveur.

Sécurité en place : mots de passe jamais stockés en clair, comparaisons à temps constant, cookie de session signé HMAC (HttpOnly, SameSite, Secure en HTTPS), expiration 12 h, clé obligatoire côté client, blocage 5 min après 10 tentatives de connexion ratées.

---

## 7. À savoir sur Render

- **Plan gratuit** : le service s'endort après 15 min sans requête. Les signaux de vie toutes les 10 s le gardent éveillé tant qu'au moins un client tourne. Au réveil, la première connexion peut prendre ~30 s : le client attend patiemment.
- **Disque éphémère** : sur le plan gratuit, `data/midnight.db` est effacé à chaque redéploiement (les machines réapparaissent dès leur premier signal). Pour conserver l'historique, prends un plan avec disque persistant et pointe `DATA_DIR` dessus.
- **HTTPS** : fourni par Render, rien à configurer.

---

## 8. API (si tu veux brancher autre chose)

| Route | Auth | Rôle |
|---|---|---|
| `POST /api/heartbeat` | clé `X-Agent-Key` | signal de vie d'un PC |
| `POST /api/offline` | clé `X-Agent-Key` | déconnexion annoncée |
| `POST /api/login` | identifiant + mot de passe | ouvre une session |
| `POST /api/logout` | session | ferme la session |
| `GET /api/agents` | session | état complet du parc (JSON) |
| `DELETE /api/agents/<id>` | session | retire une fiche |
| `GET /healthz` | — | sonde de santé Render |

---

## 9. Pistes d'évolution

Le socle est prêt pour la suite : CPU/RAM/disque remontés par le client, alertes (e-mail/Discord) quand une machine tombe, historique de disponibilité, groupes de machines, rôles par compte, export CSV.
