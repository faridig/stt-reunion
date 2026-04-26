#!/usr/bin/env bash
# vm_startup.sh
# -------------
# Script exécuté automatiquement à chaque démarrage de la VM GPU.
# Installé dans les métadonnées de la VM via setup_gcp.sh.
# Lance le conteneur worker qui traite la file Firestore puis éteint la VM.

set -euo pipefail

PROJECT="stt-reunion"
AR_REGION="europe-west1"
AR_REPO="stt-repo"
IMAGE="${AR_REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/nxtfood-stt:worker"

GCS_INPUT_BUCKET="stt-inputs-${PROJECT}"
GCS_OUTPUT_BUCKET="stt-outputs-${PROJECT}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a /var/log/stt-worker.log; }

log "=== Démarrage du worker STT ==="

# Installation de Docker si absent
if ! command -v docker &>/dev/null; then
  log "Installation de Docker…"
  curl -fsSL https://get.docker.com | sh
  usermod -aG docker "$(logname 2>/dev/null || echo ubuntu)"
  log "Docker installé."
fi

# Authentification Docker pour Artifact Registry
log "Authentification Artifact Registry…"
gcloud auth configure-docker "${AR_REGION}-docker.pkg.dev" --quiet

# Pull de la dernière image
log "Pull de l'image : ${IMAGE}"
docker pull "${IMAGE}"

# Arrêt du conteneur précédent s'il existe encore
docker stop nxtfood-stt-worker 2>/dev/null || true
docker rm   nxtfood-stt-worker 2>/dev/null || true

# Lancement du worker
log "Lancement du worker…"
docker run \
  --name nxtfood-stt-worker \
  --gpus all \
  --rm \
  -e GCP_PROJECT="${PROJECT}" \
  -e GCS_INPUT_BUCKET="${GCS_INPUT_BUCKET}" \
  -e GCS_OUTPUT_BUCKET="${GCS_OUTPUT_BUCKET}" \
  -e FIRESTORE_COLLECTION="jobs" \
  -e POLL_INTERVAL_SECONDS="30" \
  -e IDLE_SHUTDOWN_SECONDS="300" \
  -e HF_SECRET_NAME="projects/${PROJECT}/secrets/hf-token/versions/latest" \
  -e SMTP_HOST="smtp.office365.com" \
  -e SMTP_PORT="587" \
  -e SMTP_USER="farid.igouti@nxtfood.fr" \
  -e SMTP_FROM="farid.igouti@nxtfood.fr" \
  -e SMTP_SECRET_NAME="projects/${PROJECT}/secrets/smtp-password/versions/latest" \
  "${IMAGE}"

log "=== Worker terminé (file vide) — la VM va s'éteindre ==="
