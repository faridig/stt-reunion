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
                                                          → GCS output
                                                          → Email SMTP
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
| Worker Cloud Run GPU | `nxtfood-stt-worker` — europe-west1 — NVIDIA L4 — 8 CPU — 32 Gi — max 1 instance |
| Image interface | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:cloudrun` |
| Image worker | `europe-west1-docker.pkg.dev/stt-reunion/stt-repo/nxtfood-stt:worker` |
| Buckets GCS | `stt-inputs-stt-reunion` / `stt-outputs-stt-reunion` |
| Firestore | collection `jobs` — europe-west1 |
| Cloud Tasks | queue `stt-queue` — europe-west1 |
| SA principal | `stt-cloudrun-sa@stt-reunion.iam.gserviceaccount.com` |
| Secrets | `hf-token`, `smtp-password` (Secret Manager) |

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

---

## Points techniques importants

- **Build image worker** : toujours via Cloud Build (`bash cloud/deploy.sh gpu-worker`), jamais en local
- **WhisperX** : installer en dernier dans le Dockerfile (le resolver pip le supprime sinon)
- **Signed URL V4** : `credentials.service_account_email` + `credentials.token` — nécessite `roles/iam.serviceAccountTokenCreator` sur le projet
- **Cloud Tasks OIDC** : le SA appelant doit avoir `roles/iam.serviceAccountUser` sur lui-même
- **Firestore statuts** : `pending_upload` → `pending` → `processing` → `done` | `error`
- **Scale-to-zero** : le worker GPU démarre en ~2 min à froid (chargement modèle + téléchargement pyannote ~360 MB au 1er démarrage)
