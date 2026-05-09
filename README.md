# Transcription de réunions — NxtFood

Transcription automatique de réunions en français via WhisperX large-v3 + diarisation pyannote.
Pipeline asynchrone sur Cloud Run GPU (NVIDIA L4) — scale-to-zero, pas de VM à gérer.

---

## Architecture V2 — vue d'ensemble

### Les composants et leur rôle

**Cloud Run Interface** (`nxtfood-stt-app`) — le serveur web léger, toujours disponible
> C'est la seule chose que l'utilisateur voit. Il tourne en permanence mais ne consomme presque rien car il n'a pas de GPU et scale à zéro entre les requêtes. Son seul rôle : recevoir les informations de l'utilisateur (email, format), générer un lien d'upload temporaire, et commander la transcription. Il ne touche jamais au fichier audio.

**Cloud Storage** (`stt-inputs-stt-reunion` / `stt-outputs-stt-reunion`) — le stockage des fichiers
> Le fichier audio va directement du navigateur de l'utilisateur vers GCS, sans transiter par le serveur. C'est indispensable car Cloud Run a une limite de 32 MB sur les requêtes HTTP — un fichier MP3 d'1h dépasse largement ça. GCS n'a pas cette limite. Le fichier transcrit (.md) est aussi stocké ici avant d'être envoyé par email.

**Signed URL V4** — le mécanisme d'upload direct
> Quand l'utilisateur clique "Continuer", le serveur génère un lien temporaire (valable 1h) qui autorise le navigateur à déposer UN fichier précis dans GCS, sans avoir besoin d'identifiants GCP. C'est l'équivalent d'un bon de livraison signé : qui possède le lien peut déposer le fichier, rien de plus.

**Firestore** (collection `jobs`) — le carnet de suivi des jobs
> Chaque transcription crée un document Firestore avec un identifiant unique (`job_id`). Ce document contient le statut (`pending` → `processing` → `done`), l'email du destinataire, le chemin GCS du fichier, et les horodatages. C'est le fil conducteur entre l'interface et le worker : ils ne se parlent pas directement, ils lisent et écrivent dans Firestore.

**Cloud Tasks** — le déclencheur asynchrone
> Quand le fichier est uploadé, l'interface crée une tâche dans une file d'attente Cloud Tasks. Cloud Tasks appelle ensuite le worker GPU avec un token d'authentification (OIDC) — ce qui garantit que seul le système peut déclencher une transcription. L'avantage : si le worker est occupé ou redémarre, Cloud Tasks réessaie automatiquement.

**Cloud Run GPU Worker** (`nxtfood-stt-worker`) — le moteur de transcription, éteint par défaut
> C'est le seul composant avec un GPU (NVIDIA L4). Il est **éteint** quand personne ne transcrit — il ne coûte rien. Il démarre automatiquement (~2 min) quand Cloud Tasks lui envoie une tâche, traite le fichier, puis s'éteint à nouveau. Il exécute dans l'ordre : téléchargement GCS → conversion audio → WhisperX (transcription) → pyannote (qui a parlé quand) → génération Markdown → upload résultat → email.

---

### Flux complet

```
Utilisateur (navigateur)
    │
    │  [1] Saisit email + format audio → clique "Continuer"
    ▼
Interface Cloud Run (FastAPI — toujours disponible, sans GPU)
    │  [2] Génère un signed URL GCS valable 1h  ──────────────────────┐
    │  [3] Crée le job dans Firestore { status: "pending_upload" }     │
    │                                                                   │
    │◄──────────────────────────── renvoie le signed URL ──────────────┘
    │
    │  [4] Upload direct navigateur → GCS (bypass Cloud Run, pas de limite de taille)
    │       gs://stt-inputs-stt-reunion/jobs/{job_id}/audio.mp3
    │
    │  [5] Clique "Lancer la transcription"
    ▼
Interface Cloud Run
    │  [6] Met le job en { status: "pending" } dans Firestore
    │  [7] Crée une tâche Cloud Tasks → POST /process (token OIDC)
    ▼
Cloud Tasks (file d'attente — retry automatique)
    │  [8] Appelle le worker GPU avec authentification
    ▼
Worker Cloud Run GPU (NVIDIA L4 — démarrait à zéro, cold start ~2 min)
    │  [9]  Lit le job dans Firestore → { status: "processing" }
    │  [10] Télécharge audio depuis GCS
    │  [11] Conversion MP3/WAV/FLAC → WAV 16kHz mono (ffmpeg)
    │  [12] WhisperX large-v3 → texte brut + timestamps
    │  [13] Alignement phonétique + diarisation pyannote (qui parle quand)
    │  [14] Génère le fichier Markdown structuré par intervenant
    │  [15] Upload .md → gs://stt-outputs-stt-reunion/jobs/{job_id}/
    │  [16] Met le job en { status: "done" } dans Firestore
    │  [17] Envoie email avec .md en pièce jointe
    │  [18] Écrit corpus.json → gs://stt-outputs-stt-reunion/jobs/{job_id}/corpus.json
    │  [19] S'éteint automatiquement (scale-to-zero)
    ▼
Utilisateur reçoit email avec transcription (~15-30 min après l'upload)

VM OVH — cron toutes les minutes
    │  [20] corpus_importer.py lit les corpus.json depuis GCS
    │  [21] INSERT dans PostgreSQL (stt_reunion.transcriptions) si non importé
    ▼
Corpus durable pour knowledge graph / RAG
```

---

## URLs de production

| Service | URL |
|---------|-----|
| Interface équipe | https://nxtfood-stt-app-444281673855.europe-west1.run.app |
| Worker GPU (protégé OIDC) | https://nxtfood-stt-worker-444281673855.europe-west1.run.app |

---

## Infrastructure GCP (projet : `stt-reunion`)

| Ressource | Valeur |
|-----------|--------|
| Interface Cloud Run | `nxtfood-stt-app` — europe-west1 |
| Worker Cloud Run GPU | `nxtfood-stt-worker` — europe-west1 — NVIDIA L4 (24 Go VRAM) — 8 CPU — 32 Gi RAM |
| Image interface | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:cloudrun` |
| Image worker | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:worker` |
| Bucket input | `gs://stt-inputs-stt-reunion` |
| Bucket output | `gs://stt-outputs-stt-reunion` — lifecycle 7 jours |
| Firestore | collection `jobs` — europe-west1 |
| Cloud Tasks | queue `stt-queue` — europe-west1 |
| Compte de service | `stt-cloudrun-sa@stt-reunion.iam.gserviceaccount.com` |
| Secrets | `hf-token`, `smtp-password` (Secret Manager) |

---

## Déploiement — mises à jour

```bash
# Redéployer tout (worker GPU + interface)
bash cloud/deploy.sh

# Redéployer l'interface uniquement (rapide, ~1 min)
bash cloud/deploy.sh cloudrun

# Builder + déployer le worker GPU (lent, ~15 min via Cloud Build)
bash cloud/deploy.sh gpu-worker

# Builder l'image worker sans déployer
bash cloud/deploy.sh build-worker
```

---

## Logs

```bash
# Logs du worker GPU (transcription en cours)
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-worker" \
  --project=stt-reunion --limit=40 --format="value(textPayload)" --freshness=30m

# Logs de l'interface
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-app" \
  --project=stt-reunion --limit=20 --format="value(textPayload)"
```

---

## Suivi des jobs

```bash
# Statut d'un job Firestore
python3 -c "
from google.cloud import firestore
db = firestore.Client(project='stt-reunion')
doc = db.collection('jobs').document('JOB_ID').get()
d = doc.to_dict()
print('status     :', d.get('status'))
print('email      :', d.get('email'))
print('started_at :', d.get('started_at'))
print('finished_at:', d.get('finished_at'))
print('error      :', d.get('error_message'))
"

# Console Firestore
# https://console.cloud.google.com/firestore/databases/-default-/data/panel/jobs?project=stt-reunion
```

Statuts possibles : `pending_upload` → `pending` → `processing` → `done` | `error`

---

## Récupérer un fichier transcrit depuis GCS

```bash
gsutil cp gs://stt-outputs-stt-reunion/jobs/JOB_ID/audio_transcription.md ./transcription.md
```

> Les fichiers sont supprimés automatiquement après **7 jours**. L'email reçu à la fin de la transcription est la copie permanente.

---

## Corpus PostgreSQL

Chaque transcription est archivée dans une base PostgreSQL sur la VM OVH (`10.0.10.130`) pour constituer un corpus durable (future utilisation : knowledge graph, RAG, embeddings).

**Fonctionnement :**
1. Le worker Cloud Run écrit un `corpus.json` dans GCS après chaque transcription (non bloquant)
2. Un script cron sur la VM OVH lit GCS toutes les minutes et insère les nouveaux fichiers dans PostgreSQL
3. PostgreSQL reste sur `localhost` — port 5432 jamais exposé à Internet

```bash
# Vérifier les dernières transcriptions importées (sur la VM OVH)
ssh farid@10.0.10.130
psql -U stt_worker -d stt_reunion -h localhost \
  -c "SELECT job_id, email, language, audio_duration, processed_at FROM transcriptions ORDER BY processed_at DESC LIMIT 10;"

# Logs du cron importer
tail -f /var/log/corpus_importer.log

# Vérifier le corpus.json d'un job dans GCS
gsutil cat gs://stt-outputs-stt-reunion/jobs/JOB_ID/corpus.json | python3 -m json.tool | head -30
```

---

## Gestion des secrets

```bash
# Mettre à jour le token HuggingFace
echo -n "hf_nouveau_token" | gcloud secrets versions add hf-token \
  --data-file=- --project=stt-reunion

# Mettre à jour le mot de passe SMTP
echo -n "nouveau_mot_de_passe" | gcloud secrets versions add smtp-password \
  --data-file=- --project=stt-reunion
```

---

## Commandes IAM utiles

```bash
# Voir les rôles de stt-cloudrun-sa
gcloud projects get-iam-policy stt-reunion \
  --flatten="bindings[].members" \
  --filter="bindings.members:stt-cloudrun-sa" \
  --format="table(bindings.role)"

# Vérifier la config CORS du bucket input
gsutil cors get gs://stt-inputs-stt-reunion
```

---

## Structure du projet

```
stt_reunion2/
├── transcriber.py          # Pipeline WhisperX (transcription + diarisation)
├── formatter.py            # Génération du Markdown structuré
├── CLAUDE.md               # Instructions Claude Code
├── .env                    # Variables locales (non commité)
├── .env.example            # Template .env
└── cloud/
    ├── app_cloud.py            # Interface FastAPI (upload direct GCS via signed URL)
    ├── worker.py               # Worker FastAPI GPU (POST /process)
    ├── notifier.py             # Envoi email SMTP (pièce jointe .md)
    ├── Dockerfile.cloudrun     # Image interface (python:3.11-slim)
    ├── Dockerfile.worker       # Image worker (nvidia/cuda:12.1.1 + WhisperX)
    ├── cloudbuild.worker.yaml  # Build Cloud Build (évite timeout réseau local)
    ├── corpus_importer.py      # Cron OVH : GCS → PostgreSQL (corpus)
    ├── requirements.cloudrun.txt
    ├── requirements.worker.txt
    ├── requirements.cloud.txt
    ├── deploy.sh               # Script de déploiement
    └── setup_gcp.sh            # Création infrastructure (une seule fois)
```

---

## Format de sortie Markdown

```markdown
# Transcription — reunion.mp3

**Date de génération :** 26/04/2026 à 16:45
**Fichier source :** `reunion.mp3`
**Durée de la réunion :** 1h 35min
**Nombre d'intervenants détectés :** 3

## Transcription

**[00:00:05] Intervenant 1 :** Bonjour à tous, on peut commencer.
**[00:00:12] Intervenant 2 :** Oui, bonjour. J'ai préparé le point sur les ventes.
```

---

## Comparaison avec les services du marché

Coût pour transcrire **1 heure de réunion en français** avec diarisation (identification des intervenants) :

| Service | Type | Prix / heure audio | Diarisation | Français | Données |
|---------|------|-------------------|-------------|----------|---------|
| **Notre solution** | Auto-hébergé (GPU Cloud) | **~$0.12** | ✅ incluse | ✅ optimisé | Privé (GCP) |
| AssemblyAI | API SaaS | ~$0.17 | ✅ (+$0.02/h) | ⚠️ générique | Envoyé à l'API |
| Sonix | SaaS | **$10.00** | ✅ incluse | ✅ 91% précision | Envoyé au service |
| Verbit (entrée) | SaaS | ~$1.45 | ✅ incluse | ✅ | Envoyé au service |
| Rev.com (IA) | SaaS | **$15.00** | ⚠️ option | ✅ | Envoyé au service |
| Trint | SaaS abonnement | ~$12–14 / fichier | ✅ incluse | ✅ 91% précision | Envoyé au service |
| Rev.com (humain) | Humain | **$119.40** | ✅ incluse | ✅ | Envoyé au service |
| Verbit (enterprise) | Enterprise | ~$1 650/mois fixe | ✅ incluse | ✅ | Envoyé au service |

### Et passer par un LLM directement ?

| Approche | Prix / heure audio | Diarisation | Remarque |
|----------|-------------------|-------------|----------|
| **Notre solution** | **~$0.12** | ✅ pyannote | Données privées, français optimisé |
| Gemini Flash 2.0 (audio natif) | ~$0.12 | ⚠️ basique | 25 tokens/s × $1/1M tokens + sortie |
| GPT-4o Mini Transcribe | ~$0.18 | ❌ non incluse | Prix à la minute ($0.003/min) |
| GPT-4o Transcribe | ~$0.36 | ❌ non incluse | Prix à la minute ($0.006/min) |
| Claude (Sonnet/Opus) | ❌ N/A | ❌ | **Ne supporte pas l'audio** — texte et images uniquement |
| Whisper API (OpenAI) + Claude (formatage) | ~$0.39 | ❌ | Pipeline en 2 étapes : Whisper ($0.36) + Claude Sonnet ($0.03) |

> Gemini Flash est le seul LLM comparable en prix, mais sa diarisation reste basique. Notre solution avec pyannote identifie les intervenants avec bien plus de précision.

---

**Notre solution est ~80× moins chère que Sonix et ~125× moins chère que Rev.com**, avec en plus :
- Les fichiers audio ne quittent jamais l'infrastructure NxtFood (RGPD)
- WhisperX large-v3 est spécifiquement performant sur le français
- Pas de limite de durée ni de nombre de fichiers par mois

---

## Coûts par réunion

Le seul coût significatif est le **worker Cloud Run GPU L4** — facturé à la seconde uniquement pendant la transcription. Tout le reste est quasi-gratuit ou dans le free tier.

Référence observée : fichier MP3 de 158 MB (~1h30 de réunion) traité en **573 secondes** (~9,5 min).

| Réunion | Durée audio | Temps de traitement estimé | Coût GPU L4¹ | Coût total estimé |
|---------|-------------|---------------------------|--------------|-------------------|
| Courte | 30 min | ~4 min | ~$0.06 | **~$0.07** |
| Standard | 1h | ~7 min | ~$0.11 | **~$0.12** |
| Longue | 1h30 | ~10 min | ~$0.16 | **~$0.17** |
| Très longue | 2h | ~13 min | ~$0.21 | **~$0.22** |

**Détail des coûts annexes (par réunion) :**

| Service | Coût | Note |
|---------|------|------|
| Cloud Run GPU L4 (8 vCPU + 32 Gi + GPU) | ~$0.06–0.21 | Seul coût variable |
| Cloud Run interface | < $0.01/mois | Scale-to-zero, quelques requêtes |
| GCS stockage (input + output) | < $0.01 | ~200 MB × lifecycle 30 jours |
| Firestore | $0.00 | Free tier largement suffisant |
| Cloud Tasks | $0.00 | Free tier (1M tâches/mois) |
| **Total mensuel (10 réunions/mois)** | **~$1.20–2.20** | |

> ¹ Tarif Cloud Run GPU L4 europe-west1 : ~$0.000265/vCPU-s + ~$0.000035/GB-s + ~$0.000815/GPU-s (vérifiez sur [cloud.google.com/run/pricing](https://cloud.google.com/run/pricing)).
> Le temps de traitement est environ **1/10 de la durée audio** avec WhisperX large-v3 sur L4.

---

## Prérequis HuggingFace

Acceptez les licences des modèles pyannote depuis votre compte HuggingFace :
- https://huggingface.co/pyannote/speaker-diarization-community-1
- https://huggingface.co/pyannote/segmentation-3.0

---

## Problèmes connus et solutions

| Problème | Cause | Solution |
|----------|-------|----------|
| 403 upload GCS | CORS non configuré | `gsutil cors set ...` sur `stt-inputs-stt-reunion` |
| `iam.serviceAccounts.actAs` 403 | SA ne peut pas s'auto-impersonner | `gcloud iam service-accounts add-iam-policy-binding ... --role=roles/iam.serviceAccountUser` |
| `storage.objects.get` 403 | SA sans lecture sur bucket input | `gcloud storage buckets add-iam-policy-binding gs://stt-inputs-stt-reunion --role=roles/storage.objectAdmin` |
| `SMTPAuthenticationError 535` | SMTP AUTH désactivé Microsoft 365 | Activer dans Exchange Admin Center → boîte → SMTP authentifié |
| Build worker timeout | nvidia-cudnn-cu12 706 MB | Utiliser Cloud Build (`bash cloud/deploy.sh gpu-worker`) |
| GPU STOCKOUT | Rupture de stock GPU en région | Cloud Run GPU L4 europe-west1 (plus stable que VM) |
