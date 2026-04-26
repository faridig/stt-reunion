"""
app_cloud.py — Interface Cloud Run V2 (FastAPI)
Le JS s'exécute dans le contexte de la page Cloud Run (pas d'iframe) :
CORS vers GCS fonctionne avec l'origine correcte.
"""

import datetime
import json
import logging
import os
import uuid

import google.auth
import google.auth.transport.requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from google.cloud import firestore, storage, tasks_v2
from google.cloud.firestore import SERVER_TIMESTAMP
from pydantic import BaseModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)

GCP_PROJECT = os.getenv("GCP_PROJECT", "stt-reunion")
GCS_INPUT_BUCKET = os.getenv("GCS_INPUT_BUCKET", "stt-inputs-stt-reunion")
CLOUD_TASKS_QUEUE = os.getenv("CLOUD_TASKS_QUEUE", "stt-queue")
CLOUD_TASKS_LOCATION = os.getenv("CLOUD_TASKS_LOCATION", "europe-west1")
WORKER_URL = os.getenv("WORKER_URL", "")
FIRESTORE_COLLECTION = os.getenv("FIRESTORE_COLLECTION", "jobs")

app = FastAPI()

# Clients GCP — initialisés une seule fois au démarrage du container
_gcs_client: storage.Client | None = None
_db_client: firestore.Client | None = None
_tasks_client: tasks_v2.CloudTasksClient | None = None


def _gcs() -> storage.Client:
    global _gcs_client
    if _gcs_client is None:
        _gcs_client = storage.Client(project=GCP_PROJECT)
    return _gcs_client


def _db() -> firestore.Client:
    global _db_client
    if _db_client is None:
        _db_client = firestore.Client(project=GCP_PROJECT)
    return _db_client


def _tasks() -> tasks_v2.CloudTasksClient:
    global _tasks_client
    if _tasks_client is None:
        _tasks_client = tasks_v2.CloudTasksClient()
    return _tasks_client


# ---------------------------------------------------------------------------
# GCP helpers
# ---------------------------------------------------------------------------

def _generate_signed_url(job_id: str, suffix: str) -> tuple[str, str]:
    """Signed URL V4 pour un PUT direct navigateur → GCS (1h de validité)."""
    blob_name = f"jobs/{job_id}/audio{suffix}"
    blob = _gcs().bucket(GCS_INPUT_BUCKET).blob(blob_name)

    credentials, _ = google.auth.default()
    credentials.refresh(google.auth.transport.requests.Request())

    url = blob.generate_signed_url(
        version="v4",
        expiration=datetime.timedelta(hours=1),
        method="PUT",
        service_account_email=credentials.service_account_email,
        access_token=credentials.token,
    )
    return url, f"gs://{GCS_INPUT_BUCKET}/{blob_name}"


def _create_job(
    job_id: str, gcs_path: str, email: str, model: str, suffix: str
) -> None:
    _db().collection(FIRESTORE_COLLECTION).document(job_id).set({
        "job_id": job_id,
        "status": "pending_upload",
        "email": email,
        "audio_gcs_path": gcs_path,
        "original_filename": f"audio{suffix}",
        "model_name": model,
        "created_at": SERVER_TIMESTAMP,
        "started_at": None,
        "finished_at": None,
        "output_gcs_path": None,
        "error_message": None,
    })
    logger.info("Job créé (pending_upload) : %s", job_id)


def _launch_job(job_id: str) -> None:
    """Passe le job en 'pending' et enqueue Cloud Tasks."""
    _db().collection(FIRESTORE_COLLECTION).document(job_id).update({
        "status": "pending",
    })

    if not WORKER_URL:
        raise ValueError("WORKER_URL n'est pas défini.")

    client = _tasks()
    parent = client.queue_path(GCP_PROJECT, CLOUD_TASKS_LOCATION, CLOUD_TASKS_QUEUE)
    task = {
        "http_request": {
            "http_method": tasks_v2.HttpMethod.POST,
            "url": f"{WORKER_URL}/process",
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"job_id": job_id}).encode(),
            "oidc_token": {
                "service_account_email": f"stt-cloudrun-sa@{GCP_PROJECT}.iam.gserviceaccount.com",
                "audience": WORKER_URL,
            },
        }
    }
    client.create_task(request={"parent": parent, "task": task})
    logger.info("Tâche Cloud Tasks créée pour %s", job_id)


# ---------------------------------------------------------------------------
# API schemas
# ---------------------------------------------------------------------------

class GenerateUrlRequest(BaseModel):
    email: str
    suffix: str  # ".mp3" | ".wav" | ".flac"
    model: str


class GenerateUrlResponse(BaseModel):
    job_id: str
    upload_url: str


class LaunchRequest(BaseModel):
    job_id: str


# ---------------------------------------------------------------------------
# HTML (page unique — pas de template séparé)
# ---------------------------------------------------------------------------

PAGE_HTML = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Transcription de réunions — NxtFood</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: #f5f7fa; margin: 0; padding: 0; color: #1a1a2e; }
  .card { background: #fff; border-radius: 12px; box-shadow: 0 2px 12px rgba(0,0,0,.08);
          padding: 40px; max-width: 560px; margin: 48px auto; }
  h1 { font-size: 1.5rem; margin: 0 0 6px; }
  .subtitle { color: #555; margin: 0 0 28px; font-size: 0.95rem; line-height: 1.5; }
  label { display: block; font-weight: 600; font-size: 0.85rem;
          color: #444; margin-bottom: 5px; }
  input[type=email], select { width: 100%; padding: 10px 12px; font-size: 0.95rem;
    border: 1.5px solid #d0d5dd; border-radius: 8px; margin-bottom: 18px;
    outline: none; transition: border .2s; }
  input[type=email]:focus, select:focus { border-color: #1E6FE8; }
  .btn { display: inline-flex; align-items: center; gap: 8px; padding: 12px 24px;
         border: none; border-radius: 8px; font-size: 0.95rem; font-weight: 600;
         cursor: pointer; transition: opacity .2s; }
  .btn-primary { background: #1E6FE8; color: #fff; width: 100%; justify-content: center; }
  .btn-primary:disabled { opacity: .5; cursor: not-allowed; }
  .btn-secondary { background: #f0f4f8; color: #444; font-size: 0.88rem; margin-top: 12px; }
  .drop-zone { border: 2px dashed #b0b9c6; border-radius: 10px; padding: 36px 24px;
               text-align: center; cursor: pointer; transition: all .2s; margin-bottom: 20px; }
  .drop-zone:hover, .drop-zone.dragover { border-color: #1E6FE8; background: #f0f6ff; }
  .drop-zone .icon { font-size: 2.2rem; }
  .drop-zone .hint { color: #777; font-size: 0.88rem; margin-top: 6px; }
  #file-real { display: none; }
  .progress-wrap { margin-top: 16px; }
  .progress-track { background: #e8edf3; border-radius: 6px; height: 16px; overflow: hidden; }
  .progress-fill { height: 100%; background: #1E6FE8; width: 0%; transition: width .3s; }
  .progress-text { font-size: 0.82rem; color: #666; margin-top: 5px; }
  .alert { padding: 12px 16px; border-radius: 8px; font-size: 0.9rem; margin-top: 16px; }
  .alert-ok  { background: #d4f8e8; color: #0d6832; border: 1px solid #b0e8cc; }
  .alert-err { background: #fde8e8; color: #8b1a1a; border: 1px solid #f5c0c0; }
  .info-box { background: #f0f6ff; border: 1px solid #c2d9f8; border-radius: 8px;
              padding: 14px 16px; font-size: 0.85rem; color: #1a3f6f; line-height: 1.7;
              margin-bottom: 24px; }
  .step-badge { display: inline-block; background: #1E6FE8; color: #fff; font-size: 0.75rem;
                font-weight: 700; padding: 2px 8px; border-radius: 20px; margin-right: 6px; }
  .hidden { display: none !important; }
  .file-name { font-weight: 600; font-size: 0.92rem; margin-top: 6px; color: #1E6FE8; }
</style>
</head>
<body>
<div class="card">
  <h1>🎙️ Transcription de réunions</h1>
  <p class="subtitle">
    Uploadez votre enregistrement audio et recevez la transcription par email
    en 15 à 30 minutes.
  </p>

  <!-- ── Étape 1 : formulaire ── -->
  <div id="step1">
    <div class="info-box">
      📋 <strong>Formats :</strong> MP3, WAV, FLAC &nbsp;·&nbsp;
      ⏱️ <strong>Délai :</strong> 15-30 min &nbsp;·&nbsp;
      📧 <strong>Résultat :</strong> fichier .md par email
    </div>

    <label for="email">Adresse email</label>
    <input type="email" id="email" placeholder="prenom.nom@nxtfood.fr" />

    <label for="fmt">Format du fichier</label>
    <select id="fmt">
      <option value=".mp3">MP3</option>
      <option value=".wav">WAV</option>
      <option value=".flac">FLAC</option>
    </select>

    <label for="model">Modèle Whisper</label>
    <select id="model">
      <option value="large-v3">large-v3 — meilleure qualité (recommandé)</option>
      <option value="large-v2">large-v2</option>
      <option value="medium">medium — compromis</option>
      <option value="small">small — rapide</option>
    </select>

    <button class="btn btn-primary" id="btn-prepare" onclick="prepareUpload()">
      Continuer →
    </button>
    <div id="err1" class="alert alert-err hidden"></div>
  </div>

  <!-- ── Étape 2 : upload ── -->
  <div id="step2" class="hidden">
    <p style="margin:0 0 18px; font-size:.92rem; color:#444;">
      <span class="step-badge">2</span>
      Sélectionnez votre fichier <strong id="fmt-label"></strong>, puis uploadez-le.
    </p>

    <div class="drop-zone" id="drop-zone"
         onclick="document.getElementById('file-real').click()"
         ondragover="onDragOver(event)" ondragleave="onDragLeave()" ondrop="onDrop(event)">
      <div class="icon">📂</div>
      <div id="dz-text">Cliquez ou déposez votre fichier ici</div>
      <div class="hint" id="dz-hint">WAV · MP3 · FLAC</div>
    </div>
    <input type="file" id="file-real" onchange="onFileSelected(this)" />

    <div class="progress-wrap hidden" id="progress-wrap">
      <div class="progress-track">
        <div class="progress-fill" id="prog-fill"></div>
      </div>
      <div class="progress-text" id="prog-text"></div>
    </div>
    <div id="alert2" class="hidden"></div>

    <button class="btn btn-primary" id="btn-upload" onclick="startUpload()" disabled>
      ⬆️ Uploader le fichier
    </button>
    <button class="btn btn-secondary" onclick="resetToStep1()">← Retour</button>
  </div>

  <!-- ── Étape 3 : succès ── -->
  <div id="step3" class="hidden">
    <div class="alert alert-ok" style="font-size:.95rem; line-height:1.6;">
      ✅ <strong>Transcription lancée !</strong><br>
      Le résultat sera envoyé à <strong id="email-display"></strong>
      dans 15 à 30 minutes.<br>
      <span style="font-size:.82rem; color:#0d6832; opacity:.8;">
        Référence : <code id="job-display"></code>
      </span>
    </div>
    <button class="btn btn-secondary" style="margin-top:20px;" onclick="resetToStep1()">
      Nouvelle transcription
    </button>
  </div>
</div>

<script>
let uploadUrl = null;
let jobId = null;

// ── Étape 1 → 2 ──────────────────────────────────────────────────────────────
async function prepareUpload() {
  const email = document.getElementById('email').value.trim();
  const suffix = document.getElementById('fmt').value;
  const model  = document.getElementById('model').value;
  const errEl  = document.getElementById('err1');

  if (!email) { showErr(errEl, 'Saisissez votre adresse email.'); return; }
  if (!/^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email)) {
    showErr(errEl, 'Adresse email invalide.'); return;
  }
  errEl.classList.add('hidden');

  const btn = document.getElementById('btn-prepare');
  btn.disabled = true;
  btn.textContent = 'Préparation…';

  try {
    const resp = await fetch('/api/generate-url', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({email, suffix, model}),
    });
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || 'Erreur serveur (' + resp.status + ')');
    }
    const data = await resp.json();
    uploadUrl = data.upload_url;
    jobId     = data.job_id;

    document.getElementById('fmt-label').textContent = suffix.slice(1).toUpperCase();
    document.getElementById('step1').classList.add('hidden');
    document.getElementById('step2').classList.remove('hidden');
  } catch (e) {
    showErr(errEl, e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Continuer →';
  }
}

// ── Sélection fichier ─────────────────────────────────────────────────────────
function onFileSelected(input) {
  if (!input.files.length) return;
  const file = input.files[0];
  document.getElementById('dz-text').textContent = file.name;
  document.getElementById('dz-hint').textContent =
    (file.size / 1024 / 1024).toFixed(1) + ' MB';
  document.getElementById('btn-upload').disabled = false;
}

function onDragOver(e) {
  e.preventDefault();
  document.getElementById('drop-zone').classList.add('dragover');
}
function onDragLeave() {
  document.getElementById('drop-zone').classList.remove('dragover');
}
function onDrop(e) {
  e.preventDefault();
  document.getElementById('drop-zone').classList.remove('dragover');
  const dt = e.dataTransfer;
  if (dt.files.length) {
    document.getElementById('file-real').files = dt.files;
    onFileSelected(document.getElementById('file-real'));
  }
}

// ── Upload → GCS ─────────────────────────────────────────────────────────────
function startUpload() {
  const input = document.getElementById('file-real');
  const file  = input.files[0];
  if (!file) return;

  const alertEl   = document.getElementById('alert2');
  const progWrap  = document.getElementById('progress-wrap');
  const progFill  = document.getElementById('prog-fill');
  const progText  = document.getElementById('prog-text');
  const btn       = document.getElementById('btn-upload');

  alertEl.classList.add('hidden');
  progWrap.classList.remove('hidden');
  btn.disabled = true;
  btn.textContent = 'Upload en cours…';

  const xhr = new XMLHttpRequest();

  xhr.upload.onprogress = function(e) {
    if (!e.lengthComputable) return;
    const pct = Math.round(e.loaded / e.total * 100);
    progFill.style.width = pct + '%';
    progText.textContent = pct + '% — '
      + (e.loaded / 1024 / 1024).toFixed(1) + ' / '
      + (e.total  / 1024 / 1024).toFixed(1) + ' MB';
  };

  xhr.onload = async function() {
    if (xhr.status === 200) {
      progText.textContent = '100% — upload terminé';
      // Lance la transcription
      try {
        const r = await fetch('/api/launch', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({job_id: jobId}),
        });
        if (!r.ok) {
          const d = await r.json().catch(() => ({}));
          throw new Error('Erreur lancement (' + r.status + ') : ' + (d.detail || 'inconnue'));
        }
        // Succès
        document.getElementById('email-display').textContent =
          document.getElementById('email').value.trim();
        document.getElementById('job-display').textContent = jobId;
        document.getElementById('step2').classList.add('hidden');
        document.getElementById('step3').classList.remove('hidden');
      } catch (e) {
        showAlert(alertEl, 'err', 'Upload OK, mais erreur au lancement : ' + e.message);
        btn.disabled = false;
        btn.textContent = '⬆️ Uploader le fichier';
      }
    } else {
      showAlert(alertEl, 'err', 'Erreur GCS HTTP ' + xhr.status + '. Réessayez.');
      btn.disabled = false;
      btn.textContent = '⬆️ Uploader le fichier';
    }
  };

  xhr.onerror = function() {
    showAlert(alertEl, 'err',
      'Erreur réseau lors de l\\'upload. ' +
      'Vérifiez que la configuration CORS du bucket GCS est correcte.');
    btn.disabled = false;
    btn.textContent = '⬆️ Uploader le fichier';
  };

  xhr.open('PUT', uploadUrl);
  xhr.send(file);
}

// ── Reset ────────────────────────────────────────────────────────────────────
function resetToStep1() {
  uploadUrl = null;
  jobId     = null;
  document.getElementById('step2').classList.add('hidden');
  document.getElementById('step3').classList.add('hidden');
  document.getElementById('step1').classList.remove('hidden');
  document.getElementById('err1').classList.add('hidden');
  document.getElementById('alert2').classList.add('hidden');
  document.getElementById('progress-wrap').classList.add('hidden');
  document.getElementById('prog-fill').style.width = '0%';
  document.getElementById('file-real').value = '';
  document.getElementById('btn-upload').disabled = true;
  document.getElementById('btn-upload').textContent = '⬆️ Uploader le fichier';
  document.getElementById('dz-text').textContent = 'Cliquez ou déposez votre fichier ici';
  document.getElementById('dz-hint').textContent = 'WAV · MP3 · FLAC';
}

// ── Utilitaires ──────────────────────────────────────────────────────────────
function showErr(el, msg) {
  el.textContent = msg;
  el.classList.remove('hidden');
}
function showAlert(el, type, msg) {
  el.className = 'alert alert-' + type;
  el.textContent = msg;
  el.classList.remove('hidden');
}
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE_HTML


@app.get("/health")
def health():
    return {"status": "ok"}


# Cloud Run conserve la config de probe de l'ancienne révision Streamlit —
# ces routes évitent les redémarrages toutes les secondes.
@app.get("/_stcore/health")
def stcore_health():
    return {"status": "ok"}


@app.get("/_stcore/host-config")
def stcore_host_config():
    return {}


@app.post("/api/generate-url", response_model=GenerateUrlResponse)
def api_generate_url(req: GenerateUrlRequest):
    allowed = {".mp3", ".wav", ".flac"}
    if req.suffix not in allowed:
        raise HTTPException(status_code=400, detail=f"Format non supporté : {req.suffix}")
    if not req.email or "@" not in req.email:
        raise HTTPException(status_code=400, detail="Email invalide")

    try:
        job_id = str(uuid.uuid4())
        upload_url, gcs_path = _generate_signed_url(job_id, req.suffix)
        _create_job(
            job_id=job_id,
            gcs_path=gcs_path,
            email=req.email,
            model=req.model,
            suffix=req.suffix,
        )
        return GenerateUrlResponse(job_id=job_id, upload_url=upload_url)
    except Exception as exc:
        logger.exception("Erreur génération signed URL")
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/launch")
def api_launch(req: LaunchRequest):
    if not req.job_id:
        raise HTTPException(status_code=400, detail="job_id requis")
    try:
        _launch_job(req.job_id)
        return {"status": "ok", "job_id": req.job_id}
    except Exception as exc:
        logger.exception("Erreur lancement job %s", req.job_id)
        raise HTTPException(status_code=500, detail=str(exc))
