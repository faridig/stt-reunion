"""
app_cloud.py — Interface Cloud Run V2 (FastAPI)
Le JS s'exécute dans le contexte de la page Cloud Run (pas d'iframe) :
CORS vers GCS fonctionne avec l'origine correcte.
"""

import datetime
import json
import logging
import mimetypes
import os
import uuid

mimetypes.add_type("font/otf", ".otf")
mimetypes.add_type("font/ttf", ".ttf")

import google.auth
import google.auth.transport.requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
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
app.mount("/static", StaticFiles(directory="static"), name="static")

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
@font-face {
  font-family: 'Cocogoose Pro';
  src: url('/static/fonts/Cocogoose-Pro-Bold.otf') format('opentype');
  font-weight: 700;
  font-style: normal;
  font-display: swap;
}
@font-face {
  font-family: 'Cocogoose Pro';
  src: url('/static/fonts/Cocogoose-Pro-Text-Regular.otf') format('opentype');
  font-weight: 400;
  font-style: normal;
  font-display: swap;
}
@font-face {
  font-family: 'Cocogoose Pro';
  src: url('/static/fonts/Cocogoose-Pro-Text-Bold.otf') format('opentype');
  font-weight: 600;
  font-style: normal;
  font-display: swap;
}

*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

:root {
  --pink:   #E72377;
  --green:  #49A02F;
  --black:  #1A1A1A;
  --white:  #FFFFFF;
  --yellow: #F0C707;
}

body {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 400;
  background: var(--pink);
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 32px 16px;
  position: relative;
  overflow-x: hidden;
}

/* ── Sticker déco ── */
.deco {
  position: fixed;
  pointer-events: none;
  user-select: none;
}
.deco-star-y  { top: 5%;  left: 4%;  width: 64px; transform: rotate(12deg); }
.deco-flamme  { top: 8%;  right: 5%; width: 56px; transform: rotate(-8deg); }
.deco-star-g  { bottom: 10%; left: 6%;  width: 48px; transform: rotate(-15deg); }
.deco-rock    { bottom: 6%;  right: 4%; width: 72px; transform: rotate(5deg); }

/* ── Logo ── */
.logo-wrap {
  display: flex;
  justify-content: center;
  margin-bottom: 28px;
}
.logo-wrap img {
  height: 52px;
  filter: drop-shadow(2px 3px 0px rgba(0,0,0,0.3));
}

/* ── Card ── */
.card {
  background: var(--black);
  border-radius: 20px;
  padding: 40px 36px;
  width: 100%;
  max-width: 520px;
  border: 3px solid var(--black);
  box-shadow: 8px 10px 0px rgba(0,0,0,0.4);
  position: relative;
}

/* ── Titre ── */
.card-title {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 28px;
  line-height: 1;
  text-transform: uppercase;
  color: var(--white);
  letter-spacing: -0.01em;
  margin-bottom: 8px;
}
.card-subtitle {
  font-size: 13px;
  color: rgba(255,255,255,0.65);
  line-height: 1.5;
  margin-bottom: 28px;
}

/* ── Info box ── */
.info-box {
  background: rgba(231,35,119,0.18);
  border: 1.5px solid rgba(231,35,119,0.4);
  border-radius: 12px;
  padding: 12px 16px;
  font-size: 12px;
  color: rgba(255,255,255,0.8);
  line-height: 1.7;
  margin-bottom: 24px;
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.info-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  background: rgba(255,255,255,0.08);
  border-radius: 20px;
  padding: 3px 10px;
  font-weight: 600;
  font-size: 11px;
}

/* ── Labels & Inputs ── */
label {
  display: block;
  font-weight: 700;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: rgba(255,255,255,0.5);
  margin-bottom: 6px;
  margin-top: 18px;
}
label:first-of-type { margin-top: 0; }

input[type=email],
select {
  width: 100%;
  padding: 12px 14px;
  font-family: 'Cocogoose Pro', sans-serif;
  font-size: 14px;
  font-weight: 400;
  background: rgba(255,255,255,0.07);
  border: 1.5px solid rgba(255,255,255,0.15);
  border-radius: 10px;
  color: var(--white);
  outline: none;
  transition: border-color 0.2s, background 0.2s;
  appearance: none;
  -webkit-appearance: none;
}
input[type=email]::placeholder { color: rgba(255,255,255,0.25); }
input[type=email]:focus,
select:focus {
  border-color: var(--pink);
  background: rgba(231,35,119,0.1);
}
select option { background: #2a2a2a; color: #fff; }

/* ── Boutons ── */
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 14px 24px;
  border: none;
  border-radius: 10px;
  font-family: 'Cocogoose Pro', sans-serif;
  font-size: 14px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  cursor: pointer;
  transition: transform 0.15s, opacity 0.15s, box-shadow 0.15s;
  width: 100%;
  margin-top: 22px;
}
.btn-primary {
  background: var(--pink);
  color: var(--white);
  box-shadow: 4px 5px 0px rgba(0,0,0,0.4);
  border: 2px solid rgba(0,0,0,0.3);
}
.btn-primary:hover:not(:disabled) {
  transform: translate(-1px, -1px);
  box-shadow: 6px 7px 0px rgba(0,0,0,0.4);
}
.btn-primary:active:not(:disabled) {
  transform: scale(0.97);
  box-shadow: 2px 3px 0px rgba(0,0,0,0.4);
}
.btn-primary:disabled { opacity: 0.45; cursor: not-allowed; }

.btn-secondary {
  background: rgba(255,255,255,0.08);
  color: rgba(255,255,255,0.55);
  font-size: 12px;
  margin-top: 10px;
  padding: 10px 16px;
  box-shadow: none;
  border: 1.5px solid rgba(255,255,255,0.1);
}
.btn-secondary:hover {
  background: rgba(255,255,255,0.13);
  color: var(--white);
}

/* ── Cartouche step badge ── */
.step-cartouche {
  display: inline-block;
  background: var(--pink);
  color: var(--white);
  font-weight: 700;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  padding: 3px 12px;
  border-radius: 8px;
  transform: rotate(-4deg);
  border: 2px solid rgba(0,0,0,0.2);
  margin-bottom: 14px;
  box-shadow: 2px 3px 0px rgba(0,0,0,0.25);
}

.step-title {
  font-size: 14px;
  color: rgba(255,255,255,0.75);
  margin-bottom: 18px;
  line-height: 1.4;
}
.step-title strong { color: var(--white); font-weight: 600; }

/* ── Drop zone ── */
.drop-zone {
  border: 2px dashed rgba(231,35,119,0.5);
  border-radius: 14px;
  padding: 32px 20px;
  text-align: center;
  cursor: pointer;
  transition: all 0.2s;
  margin-bottom: 16px;
  background: rgba(231,35,119,0.06);
}
.drop-zone:hover,
.drop-zone.dragover {
  border-color: var(--pink);
  background: rgba(231,35,119,0.14);
}
.drop-zone .dz-icon {
  font-size: 2rem;
  margin-bottom: 8px;
  display: block;
}
.drop-zone .dz-label {
  font-size: 13px;
  font-weight: 600;
  color: rgba(255,255,255,0.8);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}
.drop-zone .dz-hint {
  font-size: 11px;
  color: rgba(255,255,255,0.35);
  margin-top: 5px;
}
#file-real { display: none; }

/* ── Progress ── */
.progress-wrap { margin-top: 14px; }
.progress-track {
  background: rgba(255,255,255,0.1);
  border-radius: 6px;
  height: 10px;
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  background: linear-gradient(90deg, var(--pink), #ff5ba7);
  width: 0%;
  transition: width 0.3s;
  border-radius: 6px;
}
.progress-text {
  font-size: 11px;
  color: rgba(255,255,255,0.4);
  margin-top: 6px;
  letter-spacing: 0.03em;
}

/* ── Alerts ── */
.alert {
  padding: 12px 16px;
  border-radius: 10px;
  font-size: 12px;
  margin-top: 14px;
  line-height: 1.5;
}
.alert-ok {
  background: rgba(73,160,47,0.2);
  color: #a3eab0;
  border: 1.5px solid rgba(73,160,47,0.4);
}
.alert-err {
  background: rgba(255,80,80,0.15);
  color: #ffaaaa;
  border: 1.5px solid rgba(255,80,80,0.3);
}

/* ── Succès ── */
.success-block {
  text-align: center;
  padding: 8px 0 4px;
}
.success-icon {
  font-size: 3rem;
  display: block;
  margin-bottom: 12px;
}
.success-title {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 22px;
  text-transform: uppercase;
  color: var(--white);
  line-height: 1;
  margin-bottom: 14px;
}
.success-body {
  font-size: 13px;
  color: rgba(255,255,255,0.65);
  line-height: 1.6;
  margin-bottom: 6px;
}
.success-body strong { color: var(--white); }
.success-ref {
  font-size: 10px;
  color: rgba(255,255,255,0.3);
  margin-top: 8px;
  font-family: monospace;
}

/* ── Divider ── */
.divider {
  border: none;
  border-top: 1px solid rgba(255,255,255,0.08);
  margin: 24px 0;
}

/* ── Signature bas de page ── */
.page-footer {
  margin-top: 20px;
  font-size: 11px;
  color: rgba(255,255,255,0.35);
  text-transform: uppercase;
  letter-spacing: 0.08em;
}

.hidden { display: none !important; }
</style>
</head>
<body>

<!-- Stickers déco -->
<img src="/static/assets/sticker-star-yellow.png" class="deco deco-star-y" alt="">
<img src="/static/assets/sticker-flamme.png"      class="deco deco-flamme" alt="">
<img src="/static/assets/sticker-star-green.png"  class="deco deco-star-g" alt="">
<img src="/static/assets/sticker-hand-rock.png"   class="deco deco-rock"   alt="">

<!-- Logo -->
<div class="logo-wrap">
  <img src="/static/assets/logo-white-on-transparent.png" alt="ACCRO / NxtFood">
</div>

<!-- Card principale -->
<div class="card">

  <!-- ── Étape 1 : formulaire ── -->
  <div id="step1">
    <div class="card-title">Transcription</div>
    <p class="card-subtitle">Dépose ton enregistrement et reçois la transcription par email en 15-30 min.</p>

    <div class="info-box">
      <span class="info-pill">🎵 MP3 · WAV · FLAC</span>
      <span class="info-pill">⏱ 15-30 min</span>
      <span class="info-pill">📧 Résultat .md</span>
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
    <div class="step-cartouche">Étape 2</div>
    <p class="step-title">
      Sélectionne ton fichier <strong id="fmt-label"></strong> puis uploade-le.
    </p>

    <div class="drop-zone" id="drop-zone"
         onclick="document.getElementById('file-real').click()"
         ondragover="onDragOver(event)" ondragleave="onDragLeave()" ondrop="onDrop(event)">
      <span class="dz-icon">📂</span>
      <div class="dz-label" id="dz-text">Clique ou dépose ton fichier ici</div>
      <div class="dz-hint" id="dz-hint">WAV · MP3 · FLAC</div>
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
      Uploader le fichier ↑
    </button>
    <button class="btn btn-secondary" onclick="resetToStep1()">← Retour</button>
  </div>

  <!-- ── Étape 3 : succès ── -->
  <div id="step3" class="hidden">
    <div class="success-block">
      <span class="success-icon">🎙️</span>
      <div class="success-title">Transcription lancée !</div>
      <p class="success-body">
        Le résultat sera envoyé à<br>
        <strong id="email-display"></strong><br>
        dans 15 à 30 minutes.
      </p>
      <div class="success-ref">Réf : <span id="job-display"></span></div>
    </div>
    <hr class="divider">
    <button class="btn btn-secondary" style="margin-top: 0;" onclick="resetToStep1()">
      Nouvelle transcription
    </button>
  </div>

</div>

<p class="page-footer">NxtFood · 100% végétal</p>

<script>
let uploadUrl = null;
let jobId = null;

// ── Étape 1 → 2 ──────────────────────────────────────────────────────────────
async function prepareUpload() {
  const email = document.getElementById('email').value.trim();
  const suffix = document.getElementById('fmt').value;
  const model  = document.getElementById('model').value;
  const errEl  = document.getElementById('err1');

  if (!email) { showErr(errEl, 'Saisis ton adresse email.'); return; }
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
        document.getElementById('email-display').textContent =
          document.getElementById('email').value.trim();
        document.getElementById('job-display').textContent = jobId;
        document.getElementById('step2').classList.add('hidden');
        document.getElementById('step3').classList.remove('hidden');
      } catch (e) {
        showAlert(alertEl, 'err', 'Upload OK, mais erreur au lancement : ' + e.message);
        btn.disabled = false;
        btn.textContent = 'Uploader le fichier ↑';
      }
    } else {
      showAlert(alertEl, 'err', 'Erreur GCS HTTP ' + xhr.status + '. Réessaie.');
      btn.disabled = false;
      btn.textContent = 'Uploader le fichier ↑';
    }
  };

  xhr.onerror = function() {
    showAlert(alertEl, 'err',
      'Erreur réseau lors de l\\'upload. ' +
      'Vérifie que la configuration CORS du bucket GCS est correcte.');
    btn.disabled = false;
    btn.textContent = 'Uploader le fichier ↑';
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
  document.getElementById('btn-upload').textContent = 'Uploader le fichier ↑';
  document.getElementById('dz-text').textContent = 'Clique ou dépose ton fichier ici';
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
