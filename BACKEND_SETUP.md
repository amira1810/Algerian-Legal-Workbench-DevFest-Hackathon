# BACKEND_SETUP — Sanad backend, pas à pas

Backend du projet **Sanad (سند)** : base SQLite du Journal officiel algérien (JORADP),
recherche plein texte (FTS5/BM25), génération ancrée sur des passages, garde-fou de
citation verbatim, API FastAPI et contrat CLI (`run.py`).

> L'interface est un **autre dépôt** : `frontend_devfest2026`. Elle ne contient aucune
> donnée de démonstration ; sans ce backend, elle affiche une erreur honnête.

**Ce dépôt se lance toujours depuis sa racine** : les chemins `data/jo.db` et `eval/…`
sont relatifs.

---

## 0. Prérequis

| Outil | Version | Vérifier |
|---|---|---|
| Git | récent | `git --version` |
| Python | **3.11 ou 3.12** (testé : 3.12.2) | `python --version` |
| Espace disque | ~1 Go (base 419 Mo) ; ~6 Go pour reconstruire la collection | |
| Réseau | `joradp.dz` seulement pour reconstruire la base | |

Optionnel : [Ollama](https://ollama.com) pour le mode local (sinon il faut une clé
d'un fournisseur OpenAI-compatible).

Commandes données pour **PowerShell** ; la variante **Git Bash** est indiquée quand
elle diffère.

---

## 1. Cloner

```powershell
cd $HOME\Desktop
git clone https://github.com/amira1810/Algerian-Legal-Workbench-DevFest-Hackathon.git
cd Algerian-Legal-Workbench-DevFest-Hackathon
```

```bash
# Git Bash
cd ~/Desktop
git clone https://github.com/amira1810/Algerian-Legal-Workbench-DevFest-Hackathon.git
cd Algerian-Legal-Workbench-DevFest-Hackathon
```

---

## 2. Environnement virtuel

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Si PowerShell refuse (`ExecutionPolicy`) :

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Git Bash :

```bash
python -m venv .venv
source .venv/Scripts/activate
```

Le prompt affiche `(.venv)`. **À refaire dans chaque nouveau terminal.**

---

## 3. Dépendances

Installation minimale (recommandée, ~1 min) :

```powershell
python -m pip install --upgrade pip
python -m pip install pymupdf python-docx python-dotenv fastapi uvicorn python-multipart
```

Ou le fichier fourni :

```powershell
python -m pip install -r requirements.txt
```

> `requirements.txt` liste aussi `sentence-transformers`, `numpy` et `tqdm`, qui ne
> sont **pas utilisés** par le code actuel (la recherche est du BM25 SQLite).
> `sentence-transformers` installe PyTorch, lourd et inutile ici.

Contrôle :

```powershell
python -c "import fitz, docx, fastapi, uvicorn, multipart, dotenv; print('deps OK')"
```

---

## 4. Fichier `.env` (fournisseur LLM)

```powershell
Copy-Item .env.example .env
notepad .env
```

```bash
# Git Bash
cp .env.example .env
```

**A. Cloud (OpenAI-compatible, ai-grid)**

```ini
OPENAI_API_KEY=la-cle-fournie-par-l-equipe
OPENAI_BASE_URL=https://app.ai-grid.io/v1
LLM=openai:google/gemma-4-31B
LLM_CLOUD=openai:google/gemma-4-31B
LLM_LOCAL=ollama:qwen3:4b
```

**B. 100 % local (aucune clé)**

```bash
ollama pull qwen3:4b          # une seule fois
```

```ini
LLM=ollama:qwen3:4b
LLM_CLOUD=ollama:qwen3:4b
LLM_LOCAL=ollama:qwen3:4b
OLLAMA_URL=http://localhost:11434/api/chat
```

Le sélecteur « Cloud rapide / Local · Ollama » de l'interface envoie `model_mode` ;
l'API lit alors `LLM_CLOUD` ou `LLM_LOCAL` **pour cette requête**, sans redémarrage.
Sans clé ni Ollama, la recherche et les tests fonctionnent, mais la génération échoue
avec un message explicite.

`.env` n'est **jamais** commité.

---

## 5. La base `data/jo.db` (419 Mo, non versionnée)

**A. La télécharger (recommandé, 2 min)** — la base n'est pas dans git : elle est
publiée dans les **releases** du dépôt.

1. Ouvrir
   <https://github.com/amira1810/Algerian-Legal-Workbench-DevFest-Hackathon/releases>.
2. Télécharger `jo.db` depuis la dernière release. Un lien **Google Drive** de secours
   figure dans les notes de release ; si Drive affiche « impossible d'analyser ce
   fichier », cliquez sur « Télécharger quand même ».
3. Placer le fichier dans `data/jo.db` (à la racine du dépôt).
4. Vérifier le téléchargement :

```powershell
Get-FileHash data\jo.db -Algorithm SHA256
```

Base **v1.0** (419 Mio, 439 345 152 octets) :

```
557665FD05F29AF56C00C684A5AF61FCDFBFE8F9813778DE92C77B2D7286D884C
```

Si le hash diffère, le fichier n'est pas celui de la release : retélécharger, ou lire le
SHA-256 indiqué dans les notes de la release correspondante. Une base **reconstruite** a
toujours un hash différent — ce n'est pas une erreur.

En ligne de commande (remplacer l'URL par celle de l'asset ou du lien Drive direct) :

```powershell
Invoke-WebRequest -Uri "<URL_DU_FICHIER>" -OutFile data\jo.db
```

Si la release livre `jo.db.zip` :

```powershell
Expand-Archive data\jo.db.zip -DestinationPath data -Force
```

**B. La copier depuis un coéquipier (hors ligne)** — demandez `jo.db` et placez-le dans
`data/`. Si le fichier a été copié pendant que le serveur tournait, copiez aussi
`jo.db-wal` et `jo.db-shm`, ou repliez le journal une fois le serveur arrêté :

```powershell
python -c "import sqlite3; c=sqlite3.connect('data/jo.db'); c.execute('PRAGMA wal_checkpoint(TRUNCATE)'); c.close()"
```

**C. La reconstruire (plusieurs heures, réseau requis)**

```powershell
python create_db.py --force
python scraping/scrape_joradp.py --out data/pdf --years 2020 2021 2022 2023 2024 2025 2026
python scraping/parse.py --pdf data/pdf --db data/jo.db
python scripts/collection_report.py
```

> `scrape_joradp.py` télécharge les PDF (plusieurs Go dans `data/pdf/`), `parse.py`
> les découpe en passages et construit l'index FTS5.

**Vérifier la base (quelle que soit la méthode retenue)**

```powershell
python -c "import sqlite3; c=sqlite3.connect('data/jo.db'); print('integrity', c.execute('PRAGMA integrity_check').fetchone()[0]); print('issues', c.execute('select count(*) from issue').fetchone()[0]); print('passages', c.execute('select count(*) from passage').fetchone()[0]); c.close()"
```

Attendu :

```
integrity ok
issues 1236
passages 122669
```

Contenu de référence : 1 236 numéros (618 FR / 618 AR), 29 458 textes, 84 818 articles,
122 669 passages, du 2020-01-05 au 2026-11-29.

**Publier une nouvelle base (côté équipe)** — si la collection est reconstruite, ne
remplacez pas silencieusement l'asset d'une release existante : créez un **nouveau tag**
(`v1.1-db`) avec le fichier, et mettez dans les notes le lien de téléchargement, la
taille, le nouveau SHA-256 et la commande `Get-FileHash` de vérification.

---

## 6. Tests et évaluation de la recherche (sans LLM, ~5 s)

```powershell
python -m unittest discover -s tests -v
```

Attendu : **23 tests, OK** (ceux qui lisent la base sont sautés si `data/jo.db` est
absent).

```powershell
python eval.py eval/questions.json
```

Attendu : recall@5 / @6 / @8 = **90 %** (FR 90 %, AR 90 %). C'est la mesure de la
recherche seule : si elle chute, le problème est dans la base ou l'index, pas dans le
modèle.

---

## 7. Lancer l'API

```powershell
python -m uvicorn api.main:app --port 8000
```

Laisser ce terminal ouvert. `--reload` fonctionne mais peut manquer des changements de
modules : après une modification de `api/main.py` ou de `src/`, **redémarrez**
(`Ctrl+C`, puis relancez).

Contrôles, dans un **autre** terminal :

```powershell
curl.exe http://localhost:8000/api/health
# {"issues":1236,"passages":122669,"fts":122669}

curl.exe http://localhost:8000/api/stats
# totaux + répartition FR/AR + plage de dates (affichés par la page d'accueil)
```

---

## 8. Contrat CLI de bout en bout (utilise le LLM, ~2 min / 20 questions)

```powershell
python run.py eval/questions.json answers.json
python eval.py eval/questions.json answers.json
```

Attendu : `format OK : 20 réponses`, puis ~90 % de bonnes réponses / citations exactes.
`answers.json` suit le format du sujet ; `answers_proof.json` contient la citation
exacte, la page et l'URL de chaque preuve.

> `run.py` **reprend** un run interrompu (les `id` déjà présents sont sautés). Pour
> tout recalculer, supprimez `answers.json` et `answers_proof.json` avant de relancer.

---

## 9. Brancher le frontend

- L'API écoute sur **8000**, l'interface sur **3000**.
- CORS : `http://localhost:3000`, `http://127.0.0.1:3000`, et toute origine
  `http://<hôte>:3000` (regex dans `api/main.py`).
- Côté frontend, `.env.local` doit contenir
  `NEXT_PUBLIC_API_URL=http://localhost:8000`.
- Pour une démo sur le réseau local :

```powershell
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Installation complète du frontend : voir `FRONTEND_SETUP.md` du dépôt
`frontend_devfest2026`.

---

## 10. Dépannage

| Symptôme | Cause | Solution |
|---|---|---|
| `Base introuvable : …/data/jo.db` | étape 5 non faite | télécharger `data/jo.db` (5A) |
| `Get-FileHash` ne donne pas le SHA-256 attendu | téléchargement incomplet, ou base reconstruite | retélécharger ; sinon lire le hash de la release utilisée |
| Google Drive demande une autorisation | lien non public | partage « Tout le monde disposant du lien » |
| Drive affiche « impossible d'analyser ce fichier » | fichier > 100 Mo | cliquer « Télécharger quand même » |
| `database is locked` | base déjà ouverte par un autre processus | fermer l'autre processus, ou copier les 3 fichiers `jo.db*` |
| `401` / `invalid api key` | clé absente ou fausse | corriger `OPENAI_API_KEY`, ou passer en Ollama |
| `429` / timeout du fournisseur | quota / réseau | réessayer, ou `LLM_LOCAL` + Ollama |
| `Fournisseur LLM inconnu` | `LLM` mal écrit | format `openai:<modèle>` ou `ollama:<modèle>` |
| `ModuleNotFoundError: docx` | `python-docx` absent | `python -m pip install python-docx` |
| `ModuleNotFoundError: fitz` | PyMuPDF absent | `python -m pip install pymupdf` |
| `UnicodeEncodeError` en affichant de l'arabe | console Windows en cp1252 | `chcp 65001` ou `$env:PYTHONUTF8=1` |
| Le serveur ignore mes modifications | uvicorn sans `--reload` | `Ctrl+C` puis relancer |
| `run.py` termine en 0,01 s | `answers.json` existe déjà (reprise) | supprimer `answers.json` |
| `Port 8000 already in use` | ancien processus | `netstat -ano \| findstr :8000` puis `taskkill /PID <pid> /F` |
| Une question est refusée alors que la réponse existe | `python diag.py <id>` pour la trace | vérifier la citation dans `answers_proof.json` |

---

## 11. À ne jamais commiter

| Fichier | Pourquoi |
|---|---|
| `.env` | contient `OPENAI_API_KEY` |
| `data/` | `jo.db` (419 Mo) et les PDF téléchargés |
| `answers*.json`, `draft_demo.json` | sorties de run, reproductibles |

Déjà couverts par `.gitignore`.

---

## 12. Aide-mémoire

```powershell
.\.venv\Scripts\Activate.ps1                        # venv
python -m uvicorn api.main:app --port 8000          # API
python -m unittest discover -s tests -v             # 23 tests
python eval.py eval/questions.json                  # recall seul, sans LLM
python run.py eval/questions.json answers.json      # pipeline complet
python eval.py eval/questions.json answers.json     # qualité des réponses
python -m src.validate answers.json                 # chasse aux citations inventées
python diag.py q02                                  # pourquoi une question a été refusée
python scripts/collection_report.py                 # manifeste + couverture
```

Documentation associée :

- `README.md` — contrat du CLI, collection, modèles, notes de conception.
- `api/README.md` — routes HTTP et types TypeScript.
- `docs/PIPELINE_AUDIT.md` — qualité du pipeline et méthode d'évaluation.
- `samples/README.md` — le contrat fictif à déposer dans **Vérifier**.
