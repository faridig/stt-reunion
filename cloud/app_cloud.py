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

import httpx
import google.auth
import google.auth.transport.requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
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
        expiration=datetime.timedelta(hours=3),
        method="PUT",
        service_account_email=credentials.service_account_email,
        access_token=credentials.token,
    )
    return url, f"gs://{GCS_INPUT_BUCKET}/{blob_name}"


def _create_job(
    job_id: str, gcs_path: str, email: str, model: str, suffix: str,
    meeting_subject: str = "", meeting_date: str = "", meeting_attendees: list = None,
    allow_corpus: bool = True,
) -> None:
    _db().collection(FIRESTORE_COLLECTION).document(job_id).set({
        "job_id": job_id,
        "status": "pending_upload",
        "email": email,
        "audio_gcs_path": gcs_path,
        "original_filename": f"audio{suffix}",
        "model_name": model,
        "meeting_subject": meeting_subject,
        "meeting_date": meeting_date,
        "meeting_attendees": meeting_attendees or [],
        "allow_corpus": allow_corpus,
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
        },
        "dispatch_deadline": datetime.timedelta(seconds=1800),
    }
    client.create_task(request={"parent": parent, "task": task})
    logger.info("Tâche Cloud Tasks créée pour %s", job_id)


# ---------------------------------------------------------------------------
# API schemas
# ---------------------------------------------------------------------------

class GenerateUrlRequest(BaseModel):
    suffix: str  # ".mp3" | ".wav" | ".flac"
    model: str
    meeting_subject: str = ""
    meeting_date: str = ""
    meeting_attendees: list[str] = []
    email: str = ""  # fallback si X-Auth-Request-Email manquant
    allow_corpus: bool = True  # consentement stockage corpus (BDD)


class GenerateUrlResponse(BaseModel):
    job_id: str
    upload_url: str


class LaunchRequest(BaseModel):
    job_id: str


# ---------------------------------------------------------------------------
# HTML (page unique — pas de template séparé)
# ---------------------------------------------------------------------------

LOGIN_HTML = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>accro·meet — connexion</title>
<link rel="manifest" href="/static/manifest.json">
<meta name="theme-color" content="#1A1A1A">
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

*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

:root {
  --pink:   #E72377;
  --black:  #1A1A1A;
  --white:  #FFFFFF;
}

body {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 400;
  background: var(--black);
  color: var(--white);
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  text-align: center;
  gap: 40px;
}

/* sticker badge */
.am-lockup {
  position: relative;
  display: inline-block;
  transform: rotate(-6deg);
  filter: drop-shadow(5px 6px 0 rgba(0,0,0,0.55));
}
.am-lockup .am-logo {
  display: block;
  height: 130px;
  width: auto;
}
.am-lockup .am-meet {
  position: absolute;
  right: -16px;
  bottom: -14px;
  background: var(--white);
  color: var(--black);
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 17px;
  text-transform: lowercase;
  letter-spacing: 0.28em;
  padding: 7px 16px;
  border-radius: 10px;
  border: 2.5px solid var(--black);
  transform: rotate(6deg);
}
@media (max-width: 480px) {
  .am-lockup .am-logo { height: 88px; }
  .am-lockup .am-meet { font-size: 13px; padding: 5px 12px; right: -10px; bottom: -10px; }
}

/* slogan */
.slogan {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 56px;
  line-height: 0.9;
  text-transform: uppercase;
  letter-spacing: -0.01em;
}
.slogan .accent { color: var(--pink); }
@media (max-width: 480px) {
  .slogan { font-size: 36px; }
}

/* SSO link */
.sso-link {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  padding: 10px 18px;
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 15px;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: rgba(255,255,255,0.7);
  text-decoration: none;
  border-bottom: 1.5px solid rgba(255,255,255,0.25);
  background: transparent;
  border-left: none; border-right: none; border-top: none;
  cursor: pointer;
  transition: color 0.15s, border-color 0.15s;
}
.sso-link:hover {
  color: var(--white);
  border-bottom-color: var(--white);
}
.sso-link .ms-logo {
  display: inline-grid;
  grid-template-columns: 8px 8px;
  gap: 2px;
  flex-shrink: 0;
}
.sso-link .ms-logo span { width: 8px; height: 8px; display: block; }

/* footer */
.foot {
  position: absolute;
  bottom: 24px;
  left: 50%;
  transform: translateX(-50%);
  font-family: 'Cocogoose Pro', sans-serif;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.12em;
  color: rgba(255,255,255,0.35);
}
</style>
</head>
<body>

<div class="am-lockup" role="img" aria-label="accro·meet">
  <img class="am-logo" src="/static/assets/accro-logo-pink.png" alt="ACCRO">
  <span class="am-meet">· meet ·</span>
</div>

<h1 class="slogan">
  ça transcrit<br><span class="accent">fort.</span>
</h1>

<a class="sso-link" href="/oauth2/start?rd=/">
  <span class="ms-logo">
    <span style="background:#F25022"></span>
    <span style="background:#7FBA00"></span>
    <span style="background:#00A4EF"></span>
    <span style="background:#FFB900"></span>
  </span>
  Connexion SSO →
</a>

<div class="foot">accro·meet — by Farid Igouti</div>

</body>
</html>
"""


PAGE_HTML = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>accro·meet</title>
<link rel="manifest" href="/static/manifest.json">
<meta name="theme-color" content="#E72377">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="accro·meet">
<link rel="apple-touch-icon" href="/static/assets/icon-192.png">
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

/* ── Sticker badge "accro·meet" ── */
.am-lockup {
  position: relative;
  display: inline-block;
  transform: rotate(-6deg);
  filter: drop-shadow(4px 5px 0 rgba(0,0,0,0.35));
}
.am-lockup .am-logo {
  display: block;
  height: 78px;
  width: auto;
}
.am-lockup .am-meet {
  position: absolute;
  right: -14px;
  bottom: -10px;
  background: var(--black);
  color: var(--white);
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 13px;
  text-transform: lowercase;
  letter-spacing: 0.24em;
  padding: 5px 12px;
  border-radius: 8px;
  border: 2px solid var(--white);
  transform: rotate(6deg);
}
@media (max-width: 480px) {
  .am-lockup .am-logo { height: 58px; }
  .am-lockup .am-meet { font-size: 11px; padding: 4px 10px; right: -8px; bottom: -8px; }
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
/* ── Labels & Inputs ── */
label {
  display: block;
  font-weight: 700;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: rgba(255,255,255,0.5);
  margin-bottom: 6px;
  margin-top: 20px;
}

input[type=email] {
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
}
input[type=email]::placeholder { color: rgba(255,255,255,0.25); }
input[type=email]:focus {
  border-color: var(--pink);
  background: rgba(231,35,119,0.1);
}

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

/* ── Panneau enregistreur ── */
.rec-panel {
  border: 2px dashed rgba(231,35,119,0.45);
  border-radius: 14px;
  padding: 28px 20px 22px;
  text-align: center;
  margin-bottom: 0;
  background: rgba(231,35,119,0.06);
}
.rec-timer {
  font-family: 'Cocogoose Pro', sans-serif;
  font-weight: 700;
  font-size: 44px;
  color: var(--white);
  letter-spacing: 0.05em;
  line-height: 1;
  margin-bottom: 4px;
  transition: color 0.3s;
}
.rec-timer.live { color: var(--pink); }
.rec-timer.warn { color: var(--yellow); }
.rec-limit {
  font-size: 10px;
  color: rgba(255,255,255,0.28);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin-bottom: 14px;
}
.rec-meter {
  display: flex;
  align-items: flex-end;
  justify-content: center;
  gap: 3px;
  height: 28px;
  margin-bottom: 18px;
}
.rec-bar {
  width: 5px;
  border-radius: 3px;
  min-height: 3px;
  background: rgba(231,35,119,0.3);
  transition: height 0.07s, background 0.07s;
}
.rec-controls {
  display: flex;
  gap: 8px;
  justify-content: center;
}
.btn-rec {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 9px 18px;
  border: none;
  border-radius: 10px;
  font-family: 'Cocogoose Pro', sans-serif;
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  cursor: pointer;
  transition: transform 0.15s, opacity 0.15s;
}
.btn-rec-start { background: var(--pink); color: var(--white); }
.btn-rec-pause { background: rgba(255,255,255,0.09); color: rgba(255,255,255,0.65); border: 1.5px solid rgba(255,255,255,0.14); }
.btn-rec-stop  { background: rgba(255,255,255,0.09); color: rgba(255,255,255,0.65); border: 1.5px solid rgba(255,255,255,0.14); }
.btn-rec:not(:disabled):hover { transform: translateY(-1px); opacity: 0.9; }
.btn-rec:disabled { opacity: 0.3; cursor: not-allowed; }
.rec-preview { margin-top: 18px; }
.rec-preview-label {
  font-size: 10px;
  color: rgba(255,255,255,0.35);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin-bottom: 6px;
}
.audio-player {
  display: flex;
  align-items: center;
  gap: 10px;
  background: rgba(255,255,255,0.06);
  border-radius: 10px;
  padding: 10px 14px;
}
.audio-play-btn {
  flex-shrink: 0;
  width: 34px; height: 34px;
  border-radius: 50%;
  border: none;
  background: var(--pink);
  color: var(--white);
  font-size: 13px;
  cursor: pointer;
  display: flex; align-items: center; justify-content: center;
  transition: transform 0.15s;
}
.audio-play-btn:hover { transform: scale(1.08); }
.audio-progress-wrap { flex: 1; cursor: pointer; padding: 6px 0; }
.audio-progress-track {
  background: rgba(255,255,255,0.12);
  border-radius: 4px; height: 4px; position: relative;
}
.audio-progress-fill {
  background: var(--pink); border-radius: 4px; height: 100%; width: 0%;
  pointer-events: none;
}
.audio-time {
  font-size: 10px; color: rgba(255,255,255,0.4);
  font-family: monospace; flex-shrink: 0; min-width: 36px; text-align: right;
}
.rec-size {
  font-size: 10px;
  color: rgba(255,255,255,0.3);
  margin-top: 6px;
  font-family: monospace;
}

/* ── Section envoi (email + bouton) ── */
.send-section {
  border-top: 1px solid rgba(255,255,255,0.08);
  margin-top: 24px;
  padding-top: 4px;
}
#meeting-select option {
  background: #1e1e2e;
  color: #fff;
}
</style>
</head>
<body>

<!-- Stickers déco -->
<img src="/static/assets/sticker-star-yellow.png" class="deco deco-star-y" alt="">
<img src="/static/assets/sticker-flamme.png"      class="deco deco-flamme" alt="">
<img src="/static/assets/sticker-star-green.png"  class="deco deco-star-g" alt="">
<img src="/static/assets/sticker-hand-rock.png"   class="deco deco-rock"   alt="">

<!-- Sticker badge "accro·meet" -->
<div class="logo-wrap">
  <div class="am-lockup" role="img" aria-label="accro·meet">
    <img class="am-logo" src="/static/assets/accro-logo-pink.png" alt="ACCRO">
    <span class="am-meet">· meet ·</span>
  </div>
</div>

<!-- Card principale -->
<div class="card">

  <!-- ── Étape 1 : enregistrement ── -->
  <div id="step1">
    <div class="card-title">Compte rendu de réunion avec une pincée d'IA.</div>
    <p style="font-size:13px;color:rgba(255,255,255,0.55);line-height:1.6;margin-bottom:20px;margin-top:8px;">
      Appuie sur rec. On s'occupe du reste.
    </p>

    <div class="rec-panel">
      <div class="rec-timer" id="rec-timer">00:00</div>
      <div class="rec-limit">Max 4h &nbsp;·&nbsp; <span id="rec-disk">0 MB sur disque</span></div>
      <div class="rec-meter" id="rec-meter"></div>
      <div class="rec-controls">
        <button class="btn-rec btn-rec-start" id="btn-rec-start" onclick="recStart()">⏺ REC</button>
        <button class="btn-rec btn-rec-pause" id="btn-rec-pause" onclick="recPause()" disabled>⏸ Pause</button>
        <button class="btn-rec btn-rec-stop"  id="btn-rec-stop"  onclick="recStop()"  disabled>⏹ Arrêter</button>
      </div>
      <div class="rec-preview hidden" id="rec-preview">
        <div class="rec-preview-label">Aperçu avant envoi</div>
        <audio id="rec-audio"></audio>
        <div class="audio-player">
          <button class="audio-play-btn" id="audio-play-btn" onclick="audioToggle()">▶</button>
          <div class="audio-progress-wrap" id="audio-progress-wrap">
            <div class="audio-progress-track">
              <div class="audio-progress-fill" id="audio-progress-fill"></div>
            </div>
          </div>
          <div class="audio-time" id="audio-time">0:00</div>
        </div>
        <div class="rec-size" id="rec-size"></div>
      </div>
    </div>
    <div id="rec-alert" class="hidden"></div>

    <!-- Section envoi — visible après enregistrement -->
    <div id="send-section" class="send-section hidden">
      <label for="meeting-select">Réunion concernée</label>
      <select id="meeting-select" style="width:100%;padding:10px 12px;border-radius:10px;border:none;background:rgba(255,255,255,0.12);color:#fff;font-size:14px;margin-bottom:12px;">
        <option value="">⏳ Chargement des réunions…</option>
      </select>
      <div id="err-meeting" class="alert alert-err hidden"></div>

      <label style="display:flex;align-items:flex-start;gap:10px;cursor:pointer;margin-top:8px;font-size:12px;color:rgba(255,255,255,0.7);text-transform:none;letter-spacing:0;font-weight:400;line-height:1.4;">
        <input type="checkbox" id="allow-corpus" checked
          style="margin-top:2px;width:16px;height:16px;accent-color:#E72377;flex-shrink:0;cursor:pointer;">
        <span>Conserver la retranscription pour amélioration du service IA</span>
      </label>

      <div class="progress-wrap hidden" id="progress-wrap">
        <div class="progress-track">
          <div class="progress-fill" id="prog-fill"></div>
        </div>
        <div class="progress-text" id="prog-text"></div>
      </div>
      <div id="alert-upload" class="hidden"></div>

      <button class="btn btn-primary" id="btn-upload" onclick="startUpload()">
        Envoyer →
      </button>
      <button class="btn btn-secondary" onclick="resetRecorder()">← Recommencer</button>
    </div>
  </div>

  <!-- ── Étape 2 : succès ── -->
  <div id="step2" class="hidden">
    <div class="success-block">
      <span class="success-icon">🎙️</span>
      <div class="success-title">C'est parti !</div>
      <p class="success-body">
        Votre compte rendu vous sera servi chaud dans votre boîte mail<br>
        (<strong id="email-display"></strong>)<br>
        dans 15 à 30 minutes.
      </p>
      <p class="success-body" id="meeting-display-wrap" style="display:none;margin-top:8px;font-size:13px;opacity:0.75;">
        Réunion : <strong id="meeting-display"></strong>
      </p>
      <div class="success-ref">Réf : <span id="job-display"></span></div>
    </div>
    <hr class="divider">
    <button class="btn btn-secondary" style="margin-top: 0;" onclick="resetRecorder()">
      Nouvelle transcription
    </button>
  </div>

</div>

<p class="page-footer">accro·meet — by NxtFood</p>

<script>
let uploadUrl = null;
let jobId = null;
let recordedBlob = null;
let userEmail = '';

// ── Chargement de l'email et du calendrier au démarrage ──────────────────────
(async function init() {
  const sel = document.getElementById('meeting-select');

  const [meResult, calResult] = await Promise.allSettled([
    fetch('/api/me').then(r => r.json()).catch(() => ({})),
    fetch('/api/calendar')
  ]);

  if (meResult.status === 'fulfilled') {
    userEmail = meResult.value.email || '';
    if (userEmail) document.getElementById('email-display').textContent = userEmail;
  }

  sel.options[0].textContent = '— Sélectionner une réunion —';
  if (calResult.status === 'fulfilled') {
    const r = calResult.value;
    if (r.status === 401) {
      sel.options[0].textContent = '⚠️ Session expirée — rechargez la page';
    } else if (r.ok) {
      const meetings = await r.json();
      meetings.forEach(m => {
        const opt = document.createElement('option');
        opt.value = JSON.stringify({subject: m.subject, date: m.date, attendees: m.attendees || []});
        opt.textContent = m.date + ' — ' + m.subject;
        sel.appendChild(opt);
      });
    }
  }
})();

// ── Upload → GCS (appelé depuis le bouton "Envoyer pour transcription") ────────
async function startUpload() {
  const file    = recordedBlob;
  const alertEl = document.getElementById('alert-upload');
  if (!file) return;

  const sel = document.getElementById('meeting-select');
  let meetingSubject = '', meetingDate = '', meetingAttendees = [];
  if (sel.value) {
    try {
      const m = JSON.parse(sel.value);
      meetingSubject   = m.subject;
      meetingDate      = m.date;
      meetingAttendees = m.attendees || [];
    } catch(e) {}
  }

  const btn      = document.getElementById('btn-upload');
  const progWrap = document.getElementById('progress-wrap');
  const progFill = document.getElementById('prog-fill');
  const progText = document.getElementById('prog-text');

  alertEl.classList.add('hidden');
  btn.disabled = true;
  btn.textContent = 'Préparation…';

  // 1. Génère la signed URL et crée le job Firestore
  try {
    const resp = await fetch('/api/generate-url', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({suffix: '.wav', model: 'large-v3', meeting_subject: meetingSubject, meeting_date: meetingDate, meeting_attendees: meetingAttendees, email: userEmail, allow_corpus: document.getElementById('allow-corpus').checked}),
    });
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.detail || 'Erreur serveur (' + resp.status + ')');
    }
    const data = await resp.json();
    uploadUrl = data.upload_url;
    jobId     = data.job_id;
  } catch (e) {
    showAlert(alertEl, 'err', e.message);
    btn.disabled = false;
    btn.textContent = 'Envoyer →';
    return;
  }

  // 2. Upload le fichier WAV vers GCS
  progWrap.classList.remove('hidden');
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
        document.getElementById('email-display').textContent = userEmail;
        document.getElementById('job-display').textContent = jobId;
        if (meetingSubject) {
          document.getElementById('meeting-display').textContent = meetingSubject;
          document.getElementById('meeting-display-wrap').style.display = '';
        }
        document.getElementById('step1').classList.add('hidden');
        document.getElementById('step2').classList.remove('hidden');
      } catch (e) {
        showAlert(alertEl, 'err', 'Upload OK, mais erreur au lancement : ' + e.message);
        btn.disabled = false;
        btn.textContent = 'Envoyer →';
      }
    } else {
      showAlert(alertEl, 'err', 'Erreur GCS HTTP ' + xhr.status + '. Réessaie.');
      btn.disabled = false;
      btn.textContent = 'Envoyer →';
    }
  };

  xhr.onerror = function() {
    showAlert(alertEl, 'err',
      'Erreur réseau lors de l\\'upload. ' +
      'Vérifie que la configuration CORS du bucket GCS est correcte.');
    btn.disabled = false;
    btn.textContent = 'Envoyer →';
  };

  xhr.open('PUT', uploadUrl);
  xhr.send(file);
}

// ── Reset ────────────────────────────────────────────────────────────────────
function resetRecorder() {
  uploadUrl    = null;
  jobId        = null;
  recordedBlob = null;
  document.getElementById('step2').classList.add('hidden');
  document.getElementById('step1').classList.remove('hidden');
  document.getElementById('send-section').classList.add('hidden');
  document.getElementById('err-meeting').classList.add('hidden');
  document.getElementById('alert-upload').classList.add('hidden');
  document.getElementById('progress-wrap').classList.add('hidden');
  document.getElementById('prog-fill').style.width = '0%';
  document.getElementById('meeting-select').value = '';
  document.getElementById('meeting-display-wrap').style.display = 'none';
  document.getElementById('btn-upload').disabled = false;
  document.getElementById('btn-upload').textContent = 'Envoyer →';
  recCleanup();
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

// ── Enregistreur WAV (AudioWorklet PCM 16-bit 16 kHz mono) ───────────────────
// Le Worklet reçoit le taux natif (44100/48000) via le global sampleRate
// et rééchantillonne vers targetRate (16000) par interpolation linéaire.
const WORKLET_SRC = `
class PcmCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this._targetRate = (options.processorOptions || {}).targetRate || 16000;
    this._phase = 0; // continuité de phase entre quantum
  }
  process(inputs) {
    const ch = inputs[0]?.[0];
    if (!ch || !ch.length) return true;
    const ratio  = sampleRate / this._targetRate;
    const maxOut = Math.ceil(ch.length / ratio) + 1;
    const out    = new Int16Array(maxOut);
    let n = 0;
    while (this._phase < ch.length) {
      const lo   = Math.floor(this._phase);
      const hi   = Math.min(lo + 1, ch.length - 1);
      const frac = this._phase - lo;
      const val  = ch[lo] * (1 - frac) + ch[hi] * frac;
      out[n++]   = Math.max(-32768, Math.min(32767, val * 32767 | 0));
      this._phase += ratio;
    }
    this._phase -= ch.length; // garde la phase fractionnaire pour le prochain quantum
    if (n > 0) {
      const slice = out.slice(0, n);
      this.port.postMessage(slice.buffer, [slice.buffer]);
    }
    return true;
  }
}
registerProcessor('pcm-capture', PcmCapture);
`;

const REC_SAMPLE_RATE = 16000;
const MAX_REC_SEC     = 240 * 60;
const BAR_COUNT       = 14;

let recState    = 'idle'; // idle | recording | paused | done
let audioCtx    = null;
let mediaStream = null;
let workletNode = null;
let analyserNode = null;
let recSeconds  = 0;
let recTimerInterval = null;
let meterRafId  = null;
// OPFS — écriture progressive sur disque local (zéro RAM accumulée)
let opfsFileHandle = null;
let opfsWritable   = null;
let opfsByteCount  = 0;
// Buffer temporaire 1s → flush OPFS
const FLUSH_THRESHOLD = 16000; // samples
let pendingChunks  = [];
let pendingSamples = 0;

function recInitMeter() {
  const m = document.getElementById('rec-meter');
  m.innerHTML = '';
  for (let i = 0; i < BAR_COUNT; i++) {
    const b = document.createElement('div');
    b.className = 'rec-bar';
    b.style.height = '3px';
    m.appendChild(b);
  }
}

async function recStart() {
  const alertEl = document.getElementById('rec-alert');
  alertEl.classList.add('hidden');
  try {
    if (recState === 'idle') {
      if (!navigator.storage?.getDirectory) {
        showAlert(alertEl, 'err', 'OPFS non supporté. Utilise Chrome 86+ ou Edge 86+.');
        return;
      }
      // Micro
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true }
      });
      // OPFS — fichier PCM temporaire sur disque local
      const root = await navigator.storage.getDirectory();
      opfsFileHandle = await root.getFileHandle('stt-rec.pcm', { create: true });
      opfsWritable   = await opfsFileHandle.createWritable();
      opfsByteCount  = 0;
      pendingChunks  = [];
      pendingSamples = 0;
      // AudioContext au taux natif du device (44100/48000) — pas de conflit Chrome
      // Le Worklet rééchantillonne vers REC_SAMPLE_RATE (16000 Hz) en interne
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const wBlob = new Blob([WORKLET_SRC], { type: 'application/javascript' });
      const wUrl  = URL.createObjectURL(wBlob);
      await audioCtx.audioWorklet.addModule(wUrl);
      URL.revokeObjectURL(wUrl);
      const source = audioCtx.createMediaStreamSource(mediaStream);
      workletNode  = new AudioWorkletNode(audioCtx, 'pcm-capture', {
        processorOptions: { targetRate: REC_SAMPLE_RATE }
      });
      workletNode.port.onmessage = (e) => {
        if (recState !== 'recording') return;
        pendingChunks.push(new Int16Array(e.data));
        pendingSamples += e.data.byteLength / 2;
        if (pendingSamples >= FLUSH_THRESHOLD) recFlushToOpfs();
      };
      analyserNode = audioCtx.createAnalyser();
      analyserNode.fftSize = 256;
      source.connect(analyserNode);
      source.connect(workletNode);
      recSeconds = 0;
      recInitMeter();
    }
    recState = 'recording';
    recTimerInterval = setInterval(() => {
      recSeconds++;
      recUpdateTimer();
      if (recSeconds >= MAX_REC_SEC) recStop();
    }, 1000);
    recMeterLoop();
    document.getElementById('btn-rec-start').disabled = true;
    document.getElementById('btn-rec-pause').disabled = false;
    document.getElementById('btn-rec-stop').disabled  = false;
    document.getElementById('rec-timer').classList.add('live');
    document.getElementById('rec-timer').classList.remove('warn');
  } catch(err) {
    showAlert(alertEl, 'err', 'Erreur démarrage enregistrement : ' + err.message);
    recCleanup();
  }
}

function recPause() {
  if (recState !== 'recording') return;
  recState = 'paused';
  clearInterval(recTimerInterval);
  cancelAnimationFrame(meterRafId);
  recResetBars();
  const btnStart = document.getElementById('btn-rec-start');
  btnStart.disabled = false;
  btnStart.textContent = '▶ Reprendre';
}

async function recStop() {
  if (recState === 'idle') return;
  const wasRecording = recState !== 'done';
  recState = 'done';
  clearInterval(recTimerInterval);
  cancelAnimationFrame(meterRafId);
  recResetBars();
  if (workletNode)  { workletNode.disconnect();                     workletNode = null; }
  if (mediaStream)  { mediaStream.getTracks().forEach(t=>t.stop()); mediaStream = null; }
  if (audioCtx)     { await audioCtx.close();                       audioCtx = null; }
  if (!wasRecording || !opfsFileHandle) return;

  // Flush le buffer restant puis ferme le stream OPFS
  await recFlushToOpfs();
  await opfsWritable.close();
  opfsWritable = null;

  // Lit le fichier PCM brut depuis OPFS
  const opfsFile = await opfsFileHandle.getFile();
  const pcmBuffer = await opfsFile.arrayBuffer();
  if (!pcmBuffer.byteLength) return;

  // Construit le Blob WAV en préfixant l'en-tête RIFF (zéro copie des données)
  recordedBlob = recBuildWavFromBuffer(pcmBuffer, REC_SAMPLE_RATE);
  const sizeMB = (recordedBlob.size / 1024 / 1024).toFixed(1);
  const audioEl = document.getElementById('rec-audio');
  audioEl.src = URL.createObjectURL(recordedBlob);
  document.getElementById('rec-size').textContent = sizeMB + ' MB — WAV PCM 16-bit 16 kHz mono';
  document.getElementById('rec-preview').classList.remove('hidden');
  document.getElementById('send-section').classList.remove('hidden');
  document.getElementById('meeting-select').focus();
  document.getElementById('btn-rec-start').disabled = true;
  document.getElementById('btn-rec-pause').disabled = true;
  document.getElementById('btn-rec-stop').disabled  = true;
  document.getElementById('rec-timer').classList.remove('live', 'warn');
}

function recCleanup() {
  recState = 'idle';
  pendingChunks  = [];
  pendingSamples = 0;
  opfsByteCount  = 0;
  recSeconds = 0;
  clearInterval(recTimerInterval);
  cancelAnimationFrame(meterRafId);
  if (workletNode)  { workletNode.disconnect();                     workletNode = null; }
  if (mediaStream)  { mediaStream.getTracks().forEach(t=>t.stop()); mediaStream = null; }
  if (audioCtx)     { audioCtx.close();                             audioCtx = null; }
  if (opfsWritable) { opfsWritable.abort().catch(()=>{}); opfsWritable = null; }
  recDeleteOpfsFile();
  opfsFileHandle = null;
  const timerEl = document.getElementById('rec-timer');
  if (timerEl) {
    timerEl.textContent = '00:00';
    timerEl.classList.remove('live', 'warn');
  }
  const previewEl = document.getElementById('rec-preview');
  if (previewEl) previewEl.classList.add('hidden');
  const btnStart = document.getElementById('btn-rec-start');
  if (btnStart) { btnStart.disabled = false; btnStart.textContent = '⏺ REC'; }
  const btnPause = document.getElementById('btn-rec-pause');
  if (btnPause) btnPause.disabled = true;
  const btnStop = document.getElementById('btn-rec-stop');
  if (btnStop)  btnStop.disabled = true;
}

function recUpdateTimer() {
  const h = Math.floor(recSeconds / 3600);
  const m = Math.floor((recSeconds % 3600) / 60);
  const s = recSeconds % 60;
  const pad = n => String(n).padStart(2, '0');
  document.getElementById('rec-timer').textContent =
    h > 0 ? pad(h)+':'+pad(m)+':'+pad(s) : pad(m)+':'+pad(s);
  const timerEl = document.getElementById('rec-timer');
  if (recSeconds >= MAX_REC_SEC - 300) {
    timerEl.classList.remove('live');
    timerEl.classList.add('warn');
  }
  const diskEl = document.getElementById('rec-disk');
  if (diskEl) diskEl.textContent = (opfsByteCount / 1024 / 1024).toFixed(1) + ' MB sur disque';
}

function recMeterLoop() {
  if (!analyserNode || recState !== 'recording') return;
  const data = new Uint8Array(analyserNode.frequencyBinCount);
  analyserNode.getByteFrequencyData(data);
  const bars = document.getElementById('rec-meter').children;
  const step = Math.floor(data.length / BAR_COUNT);
  for (let i = 0; i < BAR_COUNT; i++) {
    const v = data[i * step] / 255;
    bars[i].style.height = Math.max(3, v * 28) + 'px';
    bars[i].style.background = v > 0.7
      ? 'var(--pink)'
      : v > 0.35
        ? 'rgba(231,35,119,0.65)'
        : 'rgba(231,35,119,0.3)';
  }
  meterRafId = requestAnimationFrame(recMeterLoop);
}

function recResetBars() {
  const bars = document.getElementById('rec-meter').children;
  for (const b of bars) { b.style.height = '3px'; b.style.background = 'rgba(231,35,119,0.3)'; }
}

// Flush le buffer pending vers OPFS (appelé toutes les ~1s et à l'arrêt)
async function recFlushToOpfs() {
  if (!pendingChunks.length || !opfsWritable) return;
  const toFlush = pendingChunks.splice(0);
  pendingSamples = 0;
  const total  = toFlush.reduce((acc, c) => acc + c.length, 0);
  const merged = new Int16Array(total);
  let off = 0;
  for (const c of toFlush) { merged.set(c, off); off += c.length; }
  await opfsWritable.write(merged.buffer);
  opfsByteCount += merged.buffer.byteLength;
}

// Supprime le fichier PCM temporaire depuis OPFS
async function recDeleteOpfsFile() {
  try {
    const root = await navigator.storage.getDirectory();
    await root.removeEntry('stt-rec.pcm');
  } catch(e) {}
}

// Construit un Blob WAV depuis un ArrayBuffer PCM brut (zéro copie des données)
function recBuildWavFromBuffer(pcmBuffer, sampleRate) {
  const dataBytes = pcmBuffer.byteLength;
  const header    = new ArrayBuffer(44);
  const v = new DataView(header);
  const w = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off+i, s.charCodeAt(i)); };
  w(0,  'RIFF'); v.setUint32(4, 36 + dataBytes, true);
  w(8,  'WAVE'); w(12, 'fmt '); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, sampleRate, true); v.setUint32(28, sampleRate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, 'data'); v.setUint32(40, dataBytes, true);
  return new Blob([header, pcmBuffer], { type: 'audio/wav' });
}
// ── Lecteur audio custom (pas de contrôle volume) ───────────────────────────
function audioToggle() {
  const audio = document.getElementById('rec-audio');
  if (!audio.src) return;
  if (audio.paused) { audio.play(); } else { audio.pause(); }
}

(function initAudioPlayer() {
  const audio   = document.getElementById('rec-audio');
  const btn     = document.getElementById('audio-play-btn');
  const fill    = document.getElementById('audio-progress-fill');
  const timeEl  = document.getElementById('audio-time');
  const wrap    = document.getElementById('audio-progress-wrap');

  function fmtTime(s) {
    const m = Math.floor(s / 60);
    return m + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  }

  audio.addEventListener('play',  () => { btn.textContent = '⏸'; });
  audio.addEventListener('pause', () => { btn.textContent = '▶'; });
  audio.addEventListener('ended', () => { btn.textContent = '▶'; fill.style.width = '0%'; });

  audio.addEventListener('timeupdate', () => {
    if (!audio.duration) return;
    fill.style.width = (audio.currentTime / audio.duration * 100) + '%';
    timeEl.textContent = fmtTime(audio.currentTime);
  });

  wrap.addEventListener('click', (e) => {
    if (!audio.duration) return;
    const rect = wrap.getBoundingClientRect();
    audio.currentTime = ((e.clientX - rect.left) / rect.width) * audio.duration;
  });
})();
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js');
}

</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    email = (request.headers.get("X-Forwarded-Email", "")
             or request.headers.get("X-Auth-Request-Email", ""))
    if not email:
        return LOGIN_HTML
    return PAGE_HTML


@app.get("/login", response_class=HTMLResponse)
def login():
    return LOGIN_HTML


@app.get("/sw.js")
def service_worker():
    return FileResponse("static/sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/"})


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
def api_generate_url(req: GenerateUrlRequest, request: Request):
    allowed = {".mp3", ".wav", ".flac"}
    if req.suffix not in allowed:
        raise HTTPException(status_code=400, detail=f"Format non supporté : {req.suffix}")

    email = (request.headers.get("X-Forwarded-Email", "")
             or request.headers.get("X-Auth-Request-Email", "")
             or req.email)
    if not email:
        raise HTTPException(status_code=401, detail="Non authentifié")

    try:
        job_id = str(uuid.uuid4())
        upload_url, gcs_path = _generate_signed_url(job_id, req.suffix)
        _create_job(
            job_id=job_id,
            gcs_path=gcs_path,
            email=email,
            model=req.model,
            suffix=req.suffix,
            meeting_subject=req.meeting_subject,
            meeting_date=req.meeting_date,
            meeting_attendees=req.meeting_attendees,
            allow_corpus=req.allow_corpus,
        )
        return GenerateUrlResponse(job_id=job_id, upload_url=upload_url)
    except Exception as exc:
        logger.exception("Erreur génération signed URL")
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/me")
def api_me(request: Request):
    email = (request.headers.get("X-Forwarded-Email", "")
             or request.headers.get("X-Auth-Request-Email", ""))
    return {"email": email}


@app.get("/api/calendar")
def api_calendar(request: Request):
    token = request.headers.get("X-Forwarded-Access-Token", "")
    if not token:
        raise HTTPException(status_code=401, detail="token_missing")

    today = datetime.datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    now = today.isoformat() + "Z"
    end = (today + datetime.timedelta(days=7)).isoformat() + "Z"
    try:
        resp = httpx.get(
            "https://graph.microsoft.com/v1.0/me/calendarView",
            params={
                "startDateTime": now,
                "endDateTime": end,
                "$select": "subject,start,attendees",
                "$top": "50",
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        data = resp.json()
        if resp.status_code in (401, 403):
            logger.warning("Graph API calendrier %s : %s", resp.status_code, data)
            raise HTTPException(status_code=401, detail="token_expired")
        if resp.status_code != 200:
            logger.warning("Graph API calendrier %s : %s", resp.status_code, data)
            return []
        events = data.get("value", [])

        return [
            {
                "subject": e.get("subject") or "Sans titre",
                "date": e["start"]["dateTime"][:10],
                "attendees": [
                    a["emailAddress"]["name"]
                    for a in e.get("attendees", [])
                    if a.get("emailAddress", {}).get("name")
                ],
            }
            for e in events
        ]
    except Exception as exc:
        logger.warning("Erreur Graph API calendrier : %s", exc)
        return []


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
