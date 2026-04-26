#!/usr/bin/env bash
# deploy.sh
# ---------
# Redéploie Cloud Run et/ou le worker GPU après une modification du code.
# Ne recrée pas l'infrastructure (buckets, SA, secrets, etc.).
#
# Usage :
#   bash cloud/deploy.sh                 # Redéploie tout (worker GPU + app)
#   bash cloud/deploy.sh cloudrun        # Redéploie l'interface Cloud Run uniquement
#   bash cloud/deploy.sh gpu-worker      # Build + déploie le worker Cloud Run GPU
#   bash cloud/deploy.sh build-worker    # Build + push l'image worker uniquement (sans déployer)

set -euo pipefail

PROJECT="stt-reunion"
REGION="europe-west1"
AR_REGION="europe-west1"
AR_REPO="stt-repo"

GCS_INPUT_BUCKET="stt-inputs-${PROJECT}"
GCS_OUTPUT_BUCKET="stt-outputs-${PROJECT}"

IMAGE_CLOUDRUN="${AR_REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/nxtfood-stt:cloudrun"
IMAGE_WORKER="${AR_REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/nxtfood-stt:worker"

CLOUDRUN_SERVICE="nxtfood-stt-app"
CLOUDRUN_WORKER_SERVICE="nxtfood-stt-worker"

SA_CLOUDRUN="stt-cloudrun-sa@${PROJECT}.iam.gserviceaccount.com"

TARGET="${1:-all}"

# ── Helpers ───────────────────────────────────────────────────────────────────

docker_login() {
  gcloud auth print-access-token | sudo docker login \
    -u oauth2accesstoken --password-stdin "${AR_REGION}-docker.pkg.dev"
}

get_worker_url() {
  gcloud run services describe "${CLOUDRUN_WORKER_SERVICE}" \
    --region="${REGION}" --project="${PROJECT}" \
    --format="get(status.url)" 2>/dev/null || echo ""
}

# ── Déploiement interface (Cloud Run standard) ────────────────────────────────

deploy_cloudrun() {
  echo "▶ Build et push image Cloud Run…"
  docker_login
  sudo docker build -f cloud/Dockerfile.cloudrun -t "${IMAGE_CLOUDRUN}" .
  sudo docker push "${IMAGE_CLOUDRUN}"

  WORKER_URL=$(get_worker_url)
  if [[ -z "${WORKER_URL}" ]]; then
    echo "   ⚠ WORKER_URL introuvable — déployer d'abord le worker GPU (bash cloud/deploy.sh gpu-worker)"
  fi

  echo "▶ Déploiement Cloud Run interface (${CLOUDRUN_SERVICE})…"
  gcloud run deploy "${CLOUDRUN_SERVICE}" \
    --image="${IMAGE_CLOUDRUN}" \
    --region="${REGION}" \
    --platform=managed \
    --service-account="${SA_CLOUDRUN}" \
    --set-env-vars="GCP_PROJECT=${PROJECT},GCS_INPUT_BUCKET=${GCS_INPUT_BUCKET},CLOUD_TASKS_QUEUE=stt-queue,CLOUD_TASKS_LOCATION=${REGION},WORKER_URL=${WORKER_URL},FIRESTORE_COLLECTION=jobs" \
    --project="${PROJECT}"

  URL=$(gcloud run services describe "${CLOUDRUN_SERVICE}" \
    --region="${REGION}" --project="${PROJECT}" \
    --format="get(status.url)")
  echo "   ✓ Interface mise à jour : ${URL}"
}

# ── Déploiement worker Cloud Run GPU ─────────────────────────────────────────

deploy_gpu_worker() {
  build_worker

  # IAM : SA autorisé à lire les secrets AVANT le déploiement
  echo "▶ IAM : accès Secret Manager pour ${SA_CLOUDRUN}…"
  gcloud projects add-iam-policy-binding "${PROJECT}" \
    --member="serviceAccount:${SA_CLOUDRUN}" \
    --role="roles/secretmanager.secretAccessor" \
    --condition=None

  echo "▶ Déploiement worker sur Cloud Run GPU (L4 — ${REGION})…"
  gcloud run deploy "${CLOUDRUN_WORKER_SERVICE}" \
    --image="${IMAGE_WORKER}" \
    --region="${REGION}" \
    --gpu=1 \
    --gpu-type=nvidia-l4 \
    --cpu=8 \
    --memory=32Gi \
    --concurrency=1 \
    --max-instances=1 \
    --timeout=3600 \
    --no-allow-unauthenticated \
    --service-account="${SA_CLOUDRUN}" \
    --set-secrets="HF_TOKEN=hf-token:latest,SMTP_PASSWORD=smtp-password:latest" \
    --set-env-vars="GCP_PROJECT=${PROJECT},GCS_INPUT_BUCKET=${GCS_INPUT_BUCKET},GCS_OUTPUT_BUCKET=${GCS_OUTPUT_BUCKET},FIRESTORE_COLLECTION=jobs,SMTP_HOST=smtp.office365.com,SMTP_PORT=587,SMTP_USER=farid.igouti@nxtfood.fr,SMTP_FROM=farid.igouti@nxtfood.fr" \
    --execution-environment=gen2 \
    --no-cpu-throttling \
    --no-gpu-zonal-redundancy \
    --cpu-boost \
    --project="${PROJECT}"

  # IAM : SA_CLOUDRUN (frontend) autorisé à invoquer le worker
  gcloud run services add-iam-policy-binding "${CLOUDRUN_WORKER_SERVICE}" \
    --region="${REGION}" \
    --member="serviceAccount:${SA_CLOUDRUN}" \
    --role="roles/run.invoker" \
    --project="${PROJECT}"

  WORKER_URL=$(get_worker_url)
  echo "   ✓ Worker Cloud Run GPU déployé : ${WORKER_URL}"
  echo ""
  echo "   → Redéployer l'interface pour propager WORKER_URL :"
  echo "     bash cloud/deploy.sh cloudrun"
}

# ── Build + push image worker via Cloud Build ─────────────────────────────────
# Cloud Build utilise le réseau Google → pas de timeout sur les gros fichiers
# (ex: nvidia-cudnn-cu12 706 MB). Plus besoin de sudo docker ni de docker login.

build_worker() {
  echo "▶ Build de l'image Worker via Cloud Build (réseau Google)…"
  gcloud builds submit \
    --config=cloud/cloudbuild.worker.yaml \
    --substitutions="_IMAGE_WORKER=${IMAGE_WORKER}" \
    --timeout=3600 \
    --project="${PROJECT}" \
    .
  echo "   ✓ Image worker poussée : ${IMAGE_WORKER}"
}

# ── Dispatch ──────────────────────────────────────────────────────────────────

case "${TARGET}" in
  cloudrun)     deploy_cloudrun ;;
  gpu-worker)   deploy_gpu_worker ;;
  build-worker) build_worker ;;
  all)
    deploy_gpu_worker
    deploy_cloudrun
    ;;
  *)
    echo "Usage : $0 [cloudrun|gpu-worker|build-worker|all]"
    exit 1
    ;;
esac

echo ""
echo "✅ Déploiement terminé."
