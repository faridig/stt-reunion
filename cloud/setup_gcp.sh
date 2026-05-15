#!/usr/bin/env bash
# setup_gcp.sh
# ------------
# Mise en place complète de l'infrastructure GCP pour la V2.
# À exécuter UNE SEULE FOIS depuis un poste avec gcloud configuré.
# Idempotent : peut être relancé sans effet de bord.
#
# Usage :
#   cd stt_reunion2
#   bash cloud/setup_gcp.sh

set -euo pipefail

# ── Variables ─────────────────────────────────────────────────────────────────

PROJECT="stt-reunion"
REGION="europe-west1"
VM_ZONE="europe-west4-a"
VM_NAME="stt-gpu-vm"
AR_REGION="europe-west1"
AR_REPO="stt-repo"

GCS_INPUT_BUCKET="stt-inputs-${PROJECT}"
GCS_OUTPUT_BUCKET="stt-outputs-${PROJECT}"
FIRESTORE_COLLECTION="jobs"
TASKS_QUEUE="stt-queue"

SA_CLOUDRUN="stt-cloudrun-sa"
SA_FUNCTION="stt-function-sa"
SA_WORKER="stt-worker-sa"

IMAGE_CLOUDRUN="${AR_REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/nxtfood-stt:cloudrun"
IMAGE_WORKER="${AR_REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/nxtfood-stt:worker"

CLOUDRUN_SERVICE="nxtfood-stt-app"
FUNCTION_NAME="start-vm"

echo "════════════════════════════════════════════════════════"
echo " Setup GCP — NxtFood STT V2"
echo " Projet : ${PROJECT} | Région : ${REGION}"
echo "════════════════════════════════════════════════════════"
echo ""

gcloud config set project "${PROJECT}"

# ── 1. Activation des APIs ────────────────────────────────────────────────────

echo "▶ 1/10 Activation des APIs…"
gcloud services enable \
  run.googleapis.com \
  cloudfunctions.googleapis.com \
  cloudtasks.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  compute.googleapis.com \
  --project="${PROJECT}"
echo "   ✓ APIs activées"

# ── 2. Buckets Cloud Storage ──────────────────────────────────────────────────

echo "▶ 2/10 Création des buckets GCS…"
for BUCKET in "${GCS_INPUT_BUCKET}" "${GCS_OUTPUT_BUCKET}"; do
  if ! gsutil ls -b "gs://${BUCKET}" &>/dev/null; then
    gsutil mb -p "${PROJECT}" -l "${REGION}" -b on "gs://${BUCKET}"
    echo "   ✓ Bucket créé : gs://${BUCKET}"
  else
    echo "   ✓ Bucket existant : gs://${BUCKET}"
  fi
done

# Durée de vie des fichiers : suppression auto après 30 jours
gsutil lifecycle set /dev/stdin "gs://${GCS_INPUT_BUCKET}" <<'EOF'
{"rule":[{"action":{"type":"Delete"},"condition":{"age":30}}]}
EOF
gsutil lifecycle set /dev/stdin "gs://${GCS_OUTPUT_BUCKET}" <<'EOF'
{"rule":[{"action":{"type":"Delete"},"condition":{"age":30}}]}
EOF
echo "   ✓ Lifecycle 30 jours configuré sur les deux buckets"

# ── 3. Firestore ──────────────────────────────────────────────────────────────

echo "▶ 3/10 Configuration Firestore…"
if ! gcloud firestore databases describe --database="(default)" --project="${PROJECT}" &>/dev/null; then
  gcloud firestore databases create \
    --location="${REGION}" \
    --project="${PROJECT}"
  echo "   ✓ Base Firestore créée"
else
  echo "   ✓ Firestore déjà configuré"
fi

# Index composite pour la requête : status == "pending" ORDER BY created_at
# --async : ne pas attendre la fin de la création (peut prendre plusieurs minutes)
gcloud firestore indexes composite create \
  --collection-group="${FIRESTORE_COLLECTION}" \
  --field-config="field-path=status,order=ascending" \
  --field-config="field-path=created_at,order=ascending" \
  --async \
  --project="${PROJECT}" 2>/dev/null || echo "   ✓ Index déjà existant"
echo "   ✓ Index Firestore en cours de création (asynchrone)"

# ── 4. File Cloud Tasks ───────────────────────────────────────────────────────

echo "▶ 4/10 Création de la queue Cloud Tasks…"
if ! gcloud tasks queues describe "${TASKS_QUEUE}" --location="${REGION}" --project="${PROJECT}" &>/dev/null; then
  gcloud tasks queues create "${TASKS_QUEUE}" \
    --location="${REGION}" \
    --max-dispatches-per-second=1 \
    --max-concurrent-dispatches=5 \
    --project="${PROJECT}"
  echo "   ✓ Queue créée : ${TASKS_QUEUE}"
else
  echo "   ✓ Queue déjà existante : ${TASKS_QUEUE}"
fi

# ── 5. Comptes de service ─────────────────────────────────────────────────────

echo "▶ 5/10 Création des comptes de service…"

for SA_NAME in "${SA_CLOUDRUN}" "${SA_FUNCTION}" "${SA_WORKER}"; do
  SA_EMAIL="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "${SA_EMAIL}" --project="${PROJECT}" &>/dev/null; then
    gcloud iam service-accounts create "${SA_NAME}" \
      --display-name="${SA_NAME}" \
      --project="${PROJECT}"
    echo "   ✓ SA créé : ${SA_EMAIL}"
  else
    echo "   ✓ SA existant : ${SA_EMAIL}"
  fi
done

# ── 6. Permissions IAM ────────────────────────────────────────────────────────

echo "▶ 6/10 Attribution des permissions IAM…"

SA_CLOUDRUN_EMAIL="${SA_CLOUDRUN}@${PROJECT}.iam.gserviceaccount.com"
SA_FUNCTION_EMAIL="${SA_FUNCTION}@${PROJECT}.iam.gserviceaccount.com"
SA_WORKER_EMAIL="${SA_WORKER}@${PROJECT}.iam.gserviceaccount.com"

# Cloud Run SA : écriture GCS input + Firestore + Cloud Tasks
gsutil iam ch "serviceAccount:${SA_CLOUDRUN_EMAIL}:roles/storage.objectCreator" "gs://${GCS_INPUT_BUCKET}"
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_CLOUDRUN_EMAIL}" \
  --role="roles/datastore.user" --condition=None --quiet
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_CLOUDRUN_EMAIL}" \
  --role="roles/cloudtasks.enqueuer" --condition=None --quiet

# Cloud Function SA : démarrage VM
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_FUNCTION_EMAIL}" \
  --role="roles/compute.instanceAdmin.v1" --condition=None --quiet

# Worker SA : GCS lecture/écriture + Firestore + Secret Manager + arrêt VM
gsutil iam ch "serviceAccount:${SA_WORKER_EMAIL}:roles/storage.objectViewer" "gs://${GCS_INPUT_BUCKET}"
gsutil iam ch "serviceAccount:${SA_WORKER_EMAIL}:roles/storage.objectCreator" "gs://${GCS_OUTPUT_BUCKET}"
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_WORKER_EMAIL}" \
  --role="roles/datastore.user" --condition=None --quiet
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_WORKER_EMAIL}" \
  --role="roles/secretmanager.secretAccessor" --condition=None --quiet
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${SA_WORKER_EMAIL}" \
  --role="roles/compute.instanceAdmin.v1" --condition=None --quiet
gcloud artifacts repositories add-iam-policy-binding "${AR_REPO}" \
  --location="${AR_REGION}" \
  --member="serviceAccount:${SA_WORKER_EMAIL}" \
  --role="roles/artifactregistry.reader" \
  --project="${PROJECT}" --quiet

echo "   ✓ Permissions IAM attribuées"

# ── 7. Secrets ────────────────────────────────────────────────────────────────

echo "▶ 7/10 Création des secrets dans Secret Manager…"

read -rsp "   Token HuggingFace (hf_...) : " HF_TOKEN_VALUE
echo ""
read -rsp "   Mot de passe Outlook SMTP  : " SMTP_PASSWORD_VALUE
echo ""

for SECRET_NAME in "hf-token" "smtp-password"; do
  if ! gcloud secrets describe "${SECRET_NAME}" --project="${PROJECT}" &>/dev/null; then
    gcloud secrets create "${SECRET_NAME}" \
      --replication-policy="automatic" \
      --project="${PROJECT}"
  fi
done

echo -n "${HF_TOKEN_VALUE}" | gcloud secrets versions add "hf-token" \
  --data-file=- --project="${PROJECT}"
echo -n "${SMTP_PASSWORD_VALUE}" | gcloud secrets versions add "smtp-password" \
  --data-file=- --project="${PROJECT}"

echo "   ✓ Secrets stockés dans Secret Manager"

# ── 8. Build et push des images Docker ───────────────────────────────────────

echo "▶ 8/10 Build et push des images Docker…"
echo "   (Assurez-vous que Docker est lancé localement)"

# Authentification Docker pour sudo via token (compatible avec sudo docker)
gcloud auth print-access-token | sudo docker login \
  -u oauth2accesstoken --password-stdin \
  "${AR_REGION}-docker.pkg.dev"

echo "   Build image Cloud Run…"
sudo docker build -f cloud/Dockerfile.cloudrun -t "${IMAGE_CLOUDRUN}" .
sudo docker push "${IMAGE_CLOUDRUN}"
echo "   ✓ Image Cloud Run poussée : ${IMAGE_CLOUDRUN}"

echo "   Build image Worker…"
sudo docker build -f cloud/Dockerfile.worker -t "${IMAGE_WORKER}" .
sudo docker push "${IMAGE_WORKER}"
echo "   ✓ Image Worker poussée : ${IMAGE_WORKER}"

# ── 9. Déploiement Cloud Function ─────────────────────────────────────────────

echo "▶ 9/10 Déploiement de la Cloud Function…"

# Cloud Functions gen2 utilise Cloud Build pour la phase de build.
# On crée l'identité Cloud Build et on lui donne les droits nécessaires.
PROJECT_NUMBER=$(gcloud projects describe "${PROJECT}" --format="get(projectNumber)")
BUILD_SA="${PROJECT_NUMBER}@cloudbuild.gserviceaccount.com"

# Le SA Compute Engine par défaut ({PROJECT_NUMBER}-compute@developer.gserviceaccount.com)
# doit exister et avoir le rôle cloudbuild.builds.builder.
# S'il a été supprimé : gcloud beta iam service-accounts undelete UID --project=PROJECT
PROJECT_NUMBER=$(gcloud projects describe "${PROJECT}" --format="get(projectNumber)")
COMPUTE_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

echo "   Attribution du rôle Cloud Build au SA Compute (${COMPUTE_SA})…"
gcloud projects add-iam-policy-binding "${PROJECT}" \
  --member="serviceAccount:${COMPUTE_SA}" \
  --role="roles/cloudbuild.builds.builder" \
  --condition=None --quiet

gcloud functions deploy "${FUNCTION_NAME}" \
  --gen2 \
  --runtime=python311 \
  --region="${REGION}" \
  --source=cloud/cloud_function \
  --entry-point=start_vm \
  --trigger-http \
  --allow-unauthenticated \
  --service-account="${SA_FUNCTION_EMAIL}" \
  --set-env-vars="GCP_PROJECT=${PROJECT},VM_NAME=${VM_NAME},VM_ZONE=${VM_ZONE}" \
  --project="${PROJECT}"

FUNCTION_URL=$(gcloud functions describe "${FUNCTION_NAME}" \
  --gen2 --region="${REGION}" --project="${PROJECT}" \
  --format="get(serviceConfig.uri)")
echo "   ✓ Cloud Function déployée : ${FUNCTION_URL}"

# ── 10. Déploiement Cloud Run ─────────────────────────────────────────────────

echo "▶ 10/10 Déploiement du service Cloud Run…"

gcloud run deploy "${CLOUDRUN_SERVICE}" \
  --image="${IMAGE_CLOUDRUN}" \
  --region="${REGION}" \
  --platform=managed \
  --allow-unauthenticated \
  --service-account="${SA_CLOUDRUN_EMAIL}" \
  --memory=512Mi \
  --cpu=1 \
  --min-instances=0 \
  --max-instances=3 \
  --set-env-vars="\
GCP_PROJECT=${PROJECT},\
GCS_INPUT_BUCKET=${GCS_INPUT_BUCKET},\
GCS_OUTPUT_BUCKET=${GCS_OUTPUT_BUCKET},\
FIRESTORE_COLLECTION=${FIRESTORE_COLLECTION},\
CLOUD_TASKS_QUEUE=${TASKS_QUEUE},\
CLOUD_TASKS_LOCATION=${REGION},\
CLOUD_FUNCTION_URL=${FUNCTION_URL}" \
  --project="${PROJECT}"

CLOUDRUN_URL=$(gcloud run services describe "${CLOUDRUN_SERVICE}" \
  --region="${REGION}" --project="${PROJECT}" \
  --format="get(status.url)")
echo "   ✓ Cloud Run déployé : ${CLOUDRUN_URL}"

# ── Configuration du startup script sur la VM ─────────────────────────────────

echo ""
echo "▶ Configuration du startup script sur la VM…"

gcloud compute instances add-metadata "${VM_NAME}" \
  --zone="${VM_ZONE}" \
  --project="${PROJECT}" \
  --metadata-from-file="startup-script=cloud/vm_startup.sh"

# Mise à jour du service account de la VM
gcloud compute instances set-service-account "${VM_NAME}" \
  --zone="${VM_ZONE}" \
  --project="${PROJECT}" \
  --service-account="${SA_WORKER_EMAIL}" \
  --scopes=cloud-platform

echo "   ✓ Startup script installé sur la VM"

# ── Résumé ────────────────────────────────────────────────────────────────────

echo ""
echo "════════════════════════════════════════════════════════"
echo " ✅  Setup terminé !"
echo "════════════════════════════════════════════════════════"
echo ""
echo "  Interface utilisateur  : ${CLOUDRUN_URL}"
echo "  Cloud Function         : ${FUNCTION_URL}"
echo "  Bucket audio (input)   : gs://${GCS_INPUT_BUCKET}"
echo "  Bucket .md (output)    : gs://${GCS_OUTPUT_BUCKET}"
echo "  Queue Cloud Tasks      : ${TASKS_QUEUE} (${REGION})"
echo ""
echo "  Partagez cette URL avec votre équipe :"
echo "  → ${CLOUDRUN_URL}"
echo ""
echo "  Pour déployer une mise à jour du code :"
echo "  → bash cloud/deploy.sh"
echo ""
