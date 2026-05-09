# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Projet

`stt_reunion2` — Transcription automatique de réunions en français pour NxtFood.
Pipeline : upload audio → WhisperX large-v3 + diarisation pyannote → fichier Markdown par intervenant.
Architecture V2 complète et opérationnelle depuis le 2026-04-26.

---

## Architecture V2 — opérationnelle

Interface **FastAPI** (Cloud Run) + Worker **FastAPI GPU** (Cloud Run L4, scale-to-zero).
Upload direct navigateur → GCS via signed URL V4 (bypass limite 32 MB Cloud Run).

```
Navigateur → [FastAPI interface] → signed URL → GCS
                                → Firestore job (pending_upload → pending)
                                → Cloud Tasks (OIDC) → [Worker GPU L4]
                                                          → WhisperX + pyannote
                                                          → GCS output (.md)
                                                          → Email SMTP
                                                          → corpus.json → GCS
                                                                             ↓
                                                          [Cron OVH — corpus_importer.py]
                                                          → PostgreSQL (stt_reunion)
```

### Fichiers clés

| Fichier | Rôle |
|---------|------|
| `cloud/app_cloud.py` | Interface FastAPI : `GET /`, `POST /api/generate-url`, `POST /api/launch` |
| `cloud/worker.py` | Worker FastAPI GPU : `POST /process` |
| `cloud/notifier.py` | Envoi email SMTP Outlook |
| `transcriber.py` | Pipeline WhisperX (copié dans l'image worker) |
| `formatter.py` | Génération Markdown (copié dans l'image worker) |
| `cloud/Dockerfile.cloudrun` | Image interface (python:3.11-slim + FastAPI + uvicorn) |
| `cloud/Dockerfile.worker` | Image worker (nvidia/cuda:12.1.1 + WhisperX v3.8.5) |
| `cloud/cloudbuild.worker.yaml` | Build worker via Cloud Build (évite timeout réseau local) |
| `cloud/corpus_importer.py` | Script cron OVH : lit corpus.json depuis GCS → INSERT PostgreSQL |
| `cloud/deploy.sh` | Déploiement (cloudrun / gpu-worker / build-worker / all) |

---

## URLs de production

| Service | URL |
|---------|-----|
| Interface FastAPI | https://nxtfood-stt-app-444281673855.europe-west1.run.app |
| Worker GPU (OIDC) | https://nxtfood-stt-worker-444281673855.europe-west1.run.app |

---

## Infrastructure GCP (projet : `stt-reunion`)

| Ressource | Valeur |
|-----------|--------|
| Interface Cloud Run | `nxtfood-stt-app` — europe-west1 |
| Worker Cloud Run GPU | `nxtfood-stt-worker` — europe-west1 — NVIDIA L4 (24 Go VRAM) — 8 CPU — 32 Gi RAM — max 1 instance |
| Image interface | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:cloudrun` |
| Image worker | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:worker` |
| Buckets GCS | `stt-inputs-stt-reunion` / `stt-outputs-stt-reunion` (lifecycle 7 jours sur output) |
| Firestore | collection `jobs` — europe-west1 |
| Cloud Tasks | queue `stt-queue` — europe-west1 |
| SA principal | `stt-cloudrun-sa@stt-reunion.iam.gserviceaccount.com` |
| Secrets | `hf-token`, `smtp-password` (Secret Manager) |
| Artifact Registry | politique de nettoyage : images taguées conservées, non-taguées supprimées après 30 jours |
| SA corpus reader | `stt-corpus-reader@stt-reunion.iam.gserviceaccount.com` — `objectViewer` sur `stt-outputs-stt-reunion` |

---

## Infrastructure OVH — Corpus PostgreSQL

VM OVH `docker-sandbox` — IP publique `54.36.121.98`, IP privée `10.0.10.130`.
Accès : `ssh farid@10.0.10.130`

| Ressource | Valeur |
|-----------|--------|
| PostgreSQL | v17 — écoute sur `localhost` uniquement (port 5432 jamais exposé) |
| Base | `stt_reunion` |
| Utilisateur | `stt_worker` |
| Table | `transcriptions` — colonnes : `job_id`, `email`, `meeting_subject`, `meeting_date`, `meeting_attendees`, `original_filename`, `audio_duration`, `language`, `model_name`, `md_content` (TEXT), `segments` (JSONB), `speaker_map` (JSONB), `gcs_audio_path`, `gcs_output_path`, `processing_time`, `created_at`, `processed_at` |
| Script cron | `/opt/stt/corpus_importer.py` — `* * * * *` |
| Credentials GCP | `/opt/stt/stt-corpus-reader.json` (clé JSON du SA `stt-corpus-reader`) |
| Config `.env` | `/opt/stt/.env` — `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `GCS_OUTPUT_BUCKET`, `GOOGLE_APPLICATION_CREDENTIALS` |
| Log cron | `/var/log/corpus_importer.log` |
| Venv Python | `/opt/stt/venv` (`google-cloud-storage`, `psycopg2-binary`, `python-dotenv`) |

---

### Champs Firestore (collection `jobs`)

| Champ | Type | Description |
|-------|------|-------------|
| `job_id` | str | UUID du job |
| `status` | str | `pending_upload` → `pending` → `processing` → `done` \| `error` |
| `email` | str | Email du demandeur (issu de `X-Forwarded-Email` oauth2-proxy) |
| `audio_gcs_path` | str | Chemin GCS du fichier audio source |
| `original_filename` | str | Nom du fichier audio |
| `model_name` | str | Modèle Whisper utilisé (ex. `large-v3`) |
| `meeting_subject` | str | Sujet de la réunion (calendrier Microsoft) |
| `meeting_date` | str | Date de la réunion (YYYY-MM-DD) |
| `meeting_attendees` | list[str] | Noms des participants extraits du calendrier Microsoft via Graph API |
| `output_gcs_path` | str | Chemin GCS du Markdown généré |
| `error_message` | str | Message d'erreur si status=error |
| `created_at` / `started_at` / `finished_at` | timestamp | Horodatages |

---

## Commandes utiles

```bash
# ── Déploiement ───────────────────────────────────────────────────────────────
bash cloud/deploy.sh                  # tout (worker GPU + interface)
bash cloud/deploy.sh cloudrun         # interface seule (~1 min)
bash cloud/deploy.sh gpu-worker       # build + déploie worker (~15 min Cloud Build)
bash cloud/deploy.sh build-worker     # build + push image worker sans déployer

# ── Logs ─────────────────────────────────────────────────────────────────────
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-worker" \
  --project=stt-reunion --limit=40 --format="value(textPayload)" --freshness=30m

gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-app" \
  --project=stt-reunion --limit=20 --format="value(textPayload)"

# ── Statut d'un job ───────────────────────────────────────────────────────────
python3 -c "
from google.cloud import firestore
db = firestore.Client(project='stt-reunion')
doc = db.collection('jobs').document('JOB_ID').get()
d = doc.to_dict()
print('status:', d.get('status'), '| error:', d.get('error_message'))
"

# ── Récupérer un fichier transcrit ───────────────────────────────────────────
gsutil cp gs://stt-outputs-stt-reunion/jobs/JOB_ID/audio_transcription.md ./transcription.md

# ── Secrets ──────────────────────────────────────────────────────────────────
echo -n "nouveau_token" | gcloud secrets versions add hf-token --data-file=- --project=stt-reunion
echo -n "nouveau_mdp"   | gcloud secrets versions add smtp-password --data-file=- --project=stt-reunion

# ── CORS bucket input ─────────────────────────────────────────────────────────
gsutil cors get gs://stt-inputs-stt-reunion
echo '[{"origin":["*"],"method":["PUT"],"responseHeader":["Content-Type"],"maxAgeSeconds":3600}]' \
  > /tmp/cors.json && gsutil cors set /tmp/cors.json gs://stt-inputs-stt-reunion

# ── Variables d'environnement du service interface ───────────────────────────
gcloud run services describe nxtfood-stt-app --region=europe-west1 --project=stt-reunion \
  --format="value(spec.template.spec.containers[0].env)"

# ── URL du worker ─────────────────────────────────────────────────────────────
gcloud run services describe nxtfood-stt-worker --region=europe-west1 --project=stt-reunion \
  --format="get(status.url)"

# ── Corpus PostgreSQL (depuis la VM OVH) ──────────────────────────────────────
# Vérifier les dernières transcriptions importées
psql -U stt_worker -d stt_reunion -h localhost \
  -c "SELECT job_id, email, language, audio_duration, processed_at FROM transcriptions ORDER BY processed_at DESC LIMIT 5;"

# Lire le contenu Markdown d'une transcription
psql -U stt_worker -d stt_reunion -h localhost \
  -c "SELECT md_content FROM transcriptions WHERE job_id = 'JOB_ID';"

# Lire un extrait des dernières transcriptions
psql -U stt_worker -d stt_reunion -h localhost \
  -c "SELECT job_id, email, left(md_content, 500) AS extrait FROM transcriptions ORDER BY processed_at DESC LIMIT 3;"

# Lire les segments JSON (timestamps + texte brut)
psql -U stt_worker -d stt_reunion -h localhost \
  -c "SELECT segments FROM transcriptions WHERE job_id = 'JOB_ID';"

# Vérifier le corpus.json d'un job dans GCS
gsutil cat gs://stt-outputs-stt-reunion/jobs/JOB_ID/corpus.json | python3 -m json.tool | head -30

# Logs du cron importer
tail -f /var/log/corpus_importer.log

# Lancer manuellement le script importer
/opt/stt/venv/bin/python /opt/stt/corpus_importer.py
```

---

## Problèmes rencontrés et solutions

| Problème | Cause | Solution |
|----------|-------|----------|
| VM STOCKOUT L4 (europe-west3-b) | Rupture de stock | Migration vers T4 europe-west4-a |
| VM STOCKOUT T4 (europe-west4-a) | Rupture de stock | Migration vers Cloud Run GPU L4 (europe-west1) |
| `No module named 'whisperx'` | pip cible Python 3.10 sur Ubuntu 22.04 | Bootstrap pip via `get-pip.py` pour python3.11 |
| Build worker timeout (nvidia-cudnn 706 MB) | Réseau local trop lent | Cloud Build (`gcloud builds submit`) |
| `whisperx.__version__` AttributeError | Attribut inexistant | Vérifier avec `from whisperx import load_model` |
| 413 upload MP3 | Limite 32 MB Cloud Run | Upload direct navigateur → GCS via signed URL V4 |
| CORS `xhr.onerror` | CORS non configuré ou `Content-Type` non autorisé | Ajouter `responseHeader: ["Content-Type"]` au CORS |
| iframe CORS null origin | `st.components.v1.html()` sandboxé | Migration Streamlit → FastAPI (JS dans la page principale) |
| `iam.serviceAccounts.actAs` 403 | SA ne peut pas s'auto-impersonner pour Cloud Tasks OIDC | `roles/iam.serviceAccountUser` sur le SA lui-même |
| `storage.objects.get` 403 | SA sans lecture sur bucket input | `roles/storage.objectAdmin` sur `stt-inputs-stt-reunion` |
| `SMTPAuthenticationError 535` | SMTP AUTH désactivé Microsoft 365 | Activer dans Exchange Admin Center → SMTP authentifié |
| `/_stcore/health` 404 en boucle | Cloud Run conserve la probe Streamlit après migration FastAPI | Routes `/_stcore/health` et `/_stcore/host-config` ajoutées à FastAPI |
| Quota mémoire GPU dépassé | `--max-instances=2` × 32 Gi > 40 Gi quota | `--max-instances=1` |
| GPU zonal redundancy refusé | Pas de quota | `--no-gpu-zonal-redundancy` |
| `SMTP_PASSWORD` vide | Lecture module-level avant injection Secret Manager | `--set-secrets` Cloud Run injecte avant démarrage |
| `gcloud run services replace` ne crée pas de nouvelle révision | Tag d'image mutable (`cloudrun`) : Cloud Run voit la même URL et ne redéploie pas | `deploy.sh` résout le digest après Cloud Build (`gcloud artifacts docker images describe … --format="get(image_summary.digest)"`) et pince l'image par digest dans le YAML |
| Emails envoyés à `lab.ia@nxtfood.fr` au lieu du demandeur | `NOTIFY_EMAIL=lab.ia@nxtfood.fr` injecté manuellement sur le worker Cloud Run | Supprimer via `gcloud run services update nxtfood-stt-worker --remove-env-vars=NOTIFY_EMAIL` — ne jamais définir `NOTIFY_EMAIL` en prod |
| `gcloud run deploy` ne crée pas de nouvelle révision pour le worker | Tag `:worker` mutable — Cloud Run détecte la même URL et réutilise la révision | `deploy.sh` résout le digest après Cloud Build et pince l'image par digest (`@sha256:…`) avant `gcloud run deploy` |
| `json.dumps` échoue sur segments WhisperX | WhisperX renvoie des scalars numpy (`float32`, `int64`) non sérialisables | `_to_json_safe()` dans `worker.py` : `.item()` sur les scalars numpy, `.tolist()` sur les arrays |
| `psycopg2` connexion échoue avec `!` dans le mot de passe | URL `postgresql://user:pass!@host` — `!` mal parsé | Utiliser `psycopg2.connect(**DB_PARAMS)` avec dict séparé au lieu d'une URL |
| `PermissionError` écriture `/var/log/corpus_importer.log` | L'utilisateur `farid` ne peut pas écrire dans `/var/log` | `sudo touch /var/log/corpus_importer.log && sudo chown farid:farid /var/log/corpus_importer.log` |
| Venv Python requis sur OVH (Ubuntu 24.10) | Ubuntu "questing" : environnement Python externally-managed | Créer venv : `python3 -m venv /opt/stt/venv && /opt/stt/venv/bin/pip install ...` |

---

## Points techniques importants

- **Build image interface** : toujours via Cloud Build (`bash cloud/deploy.sh cloudrun`) — le push local se bloque sur le réseau WSL
- **Header email oauth2-proxy** : oauth2-proxy envoie `X-Forwarded-Email` (pas `X-Auth-Request-Email`). Lire avec `request.headers.get("X-Forwarded-Email", "")`
- **Build image worker** : toujours via Cloud Build (`bash cloud/deploy.sh gpu-worker`), jamais en local
- **WhisperX** : installer en dernier dans le Dockerfile (le resolver pip le supprime sinon)
- **Signed URL V4** : `credentials.service_account_email` + `credentials.token` — nécessite `roles/iam.serviceAccountTokenCreator` sur le projet
- **Cloud Tasks OIDC** : le SA appelant doit avoir `roles/iam.serviceAccountUser` sur lui-même
- **Firestore statuts** : `pending_upload` → `pending` → `processing` → `done` | `error`
- **Scale-to-zero** : le worker GPU démarre en ~2 min à froid (chargement modèle + téléchargement pyannote ~360 MB au 1er démarrage)
- **Lifecycle bucket output** : suppression automatique après 7 jours — l'email est la copie permanente
- **Participants calendrier** : `/api/calendar` interroge Graph API avec `$select=subject,start,attendees` — les noms sont stockés dans `meeting_attendees` (Firestore) et affichés dans le Markdown via une phrase contextuelle LLM-friendly (blockquote)
- **Email de transcription** : objet `Votre réunion « … » du … a été transcrite`, corps avec instructions `/meeting-transcript-analysis` sur claude.ai, signé Farid — template dans `cloud/notifier.py`
- **`NOTIFY_EMAIL`** : variable d'env worker à ne jamais définir en prod — si présente, elle écrase le destinataire pour tous les jobs
- **Corpus pipeline (GCS pull)** : Cloud Run écrit `corpus.json` dans GCS après chaque transcription (non bloquant, dans un `try/except`). Le script cron OVH poll GCS toutes les minutes et insère les nouveaux JSON dans PostgreSQL. PostgreSQL reste sur `localhost` OVH — port 5432 jamais exposé à Internet.
- **Digest pinning worker** : `deploy.sh` résout le digest de l'image worker après Cloud Build et le passe à `gcloud run deploy --image=…@sha256:…` pour forcer une nouvelle révision (même fix que pour l'interface).
- **`corpus_importer.py` sur OVH** : utilise le venv `/opt/stt/venv`, lit `/opt/stt/.env` via `python-dotenv`, s'authentifie GCP via `/opt/stt/stt-corpus-reader.json`. La clé JSON ne doit jamais être committée.

<!-- rtk-instructions v2 -->
# RTK (Rust Token Killer) - Token-Optimized Commands

## Golden Rule

**Always prefix commands with `rtk`**. If RTK has a dedicated filter, it uses it. If not, it passes through unchanged. This means RTK is always safe to use.

**Important**: Even in command chains with `&&`, use `rtk`:
```bash
# ❌ Wrong
git add . && git commit -m "msg" && git push

# ✅ Correct
rtk git add . && rtk git commit -m "msg" && rtk git push
```

## RTK Commands by Workflow

### Build & Compile (80-90% savings)
```bash
rtk cargo build         # Cargo build output
rtk cargo check         # Cargo check output
rtk cargo clippy        # Clippy warnings grouped by file (80%)
rtk tsc                 # TypeScript errors grouped by file/code (83%)
rtk lint                # ESLint/Biome violations grouped (84%)
rtk prettier --check    # Files needing format only (70%)
rtk next build          # Next.js build with route metrics (87%)
```

### Test (60-99% savings)
```bash
rtk cargo test          # Cargo test failures only (90%)
rtk go test             # Go test failures only (90%)
rtk jest                # Jest failures only (99.5%)
rtk vitest              # Vitest failures only (99.5%)
rtk playwright test     # Playwright failures only (94%)
rtk pytest              # Python test failures only (90%)
rtk rake test           # Ruby test failures only (90%)
rtk rspec               # RSpec test failures only (60%)
rtk test <cmd>          # Generic test wrapper - failures only
```

### Git (59-80% savings)
```bash
rtk git status          # Compact status
rtk git log             # Compact log (works with all git flags)
rtk git diff            # Compact diff (80%)
rtk git show            # Compact show (80%)
rtk git add             # Ultra-compact confirmations (59%)
rtk git commit          # Ultra-compact confirmations (59%)
rtk git push            # Ultra-compact confirmations
rtk git pull            # Ultra-compact confirmations
rtk git branch          # Compact branch list
rtk git fetch           # Compact fetch
rtk git stash           # Compact stash
rtk git worktree        # Compact worktree
```

Note: Git passthrough works for ALL subcommands, even those not explicitly listed.

### GitHub (26-87% savings)
```bash
rtk gh pr view <num>    # Compact PR view (87%)
rtk gh pr checks        # Compact PR checks (79%)
rtk gh run list         # Compact workflow runs (82%)
rtk gh issue list       # Compact issue list (80%)
rtk gh api              # Compact API responses (26%)
```

### JavaScript/TypeScript Tooling (70-90% savings)
```bash
rtk pnpm list           # Compact dependency tree (70%)
rtk pnpm outdated       # Compact outdated packages (80%)
rtk pnpm install        # Compact install output (90%)
rtk npm run <script>    # Compact npm script output
rtk npx <cmd>           # Compact npx command output
rtk prisma              # Prisma without ASCII art (88%)
```

### Files & Search (60-75% savings)
```bash
rtk ls <path>           # Tree format, compact (65%)
rtk read <file>         # Code reading with filtering (60%)
rtk grep <pattern>      # Search grouped by file (75%)
rtk find <pattern>      # Find grouped by directory (70%)
```

### Analysis & Debug (70-90% savings)
```bash
rtk err <cmd>           # Filter errors only from any command
rtk log <file>          # Deduplicated logs with counts
rtk json <file>         # JSON structure without values
rtk deps                # Dependency overview
rtk env                 # Environment variables compact
rtk summary <cmd>       # Smart summary of command output
rtk diff                # Ultra-compact diffs
```

### Infrastructure (85% savings)
```bash
rtk docker ps           # Compact container list
rtk docker images       # Compact image list
rtk docker logs <c>     # Deduplicated logs
rtk kubectl get         # Compact resource list
rtk kubectl logs        # Deduplicated pod logs
```

### Network (65-70% savings)
```bash
rtk curl <url>          # Compact HTTP responses (70%)
rtk wget <url>          # Compact download output (65%)
```

### Meta Commands
```bash
rtk gain                # View token savings statistics
rtk gain --history      # View command history with savings
rtk discover            # Analyze Claude Code sessions for missed RTK usage
rtk proxy <cmd>         # Run command without filtering (for debugging)
rtk init                # Add RTK instructions to CLAUDE.md
rtk init --global       # Add RTK to ~/.claude/CLAUDE.md
```

## Token Savings Overview

| Category | Commands | Typical Savings |
|----------|----------|-----------------|
| Tests | vitest, playwright, cargo test | 90-99% |
| Build | next, tsc, lint, prettier | 70-87% |
| Git | status, log, diff, add, commit | 59-80% |
| GitHub | gh pr, gh run, gh issue | 26-87% |
| Package Managers | pnpm, npm, npx | 70-90% |
| Files | ls, read, grep, find | 60-75% |
| Infrastructure | docker, kubectl | 85% |
| Network | curl, wget | 65-70% |

Overall average: **60-90% token reduction** on common development operations.
<!-- /rtk-instructions -->