"""
worker.py
---------
Worker HTTP pour Cloud Run GPU (V2 — architecture Cloud Run GPU).
Expose POST /process {"job_id": "..."} : télécharge l'audio depuis GCS,
transcrit via WhisperX, uploade le Markdown et envoie l'email.
Cloud Run gère le scale-to-zero — plus besoin de shutdown explicite.
"""

import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.cloud import firestore, storage
from google.cloud.firestore import SERVER_TIMESTAMP
from pydantic import BaseModel

sys.path.insert(0, "/app")
from formatter import format_as_markdown, _build_speaker_map
from notifier import send_transcription
# transcriber importé lazily dans _process_job : torch + whisperx sont lourds
# et retarderaient le démarrage du container au-delà du timeout Cloud Run.

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)

GCP_PROJECT = os.getenv("GCP_PROJECT", "stt-reunion")
GCS_INPUT_BUCKET = os.getenv("GCS_INPUT_BUCKET", "stt-inputs-stt-reunion")
GCS_OUTPUT_BUCKET = os.getenv("GCS_OUTPUT_BUCKET", "stt-outputs-stt-reunion")
FIRESTORE_COLLECTION = os.getenv("FIRESTORE_COLLECTION", "jobs")
# HF_TOKEN et SMTP_PASSWORD sont injectés par Cloud Run via --set-secrets
HF_TOKEN = os.getenv("HF_TOKEN", "")


# ── Clients GCP ───────────────────────────────────────────────────────────────

def _db() -> firestore.Client:
    return firestore.Client(project=GCP_PROJECT)


def _gcs() -> storage.Client:
    return storage.Client(project=GCP_PROJECT)


# ── Firestore ─────────────────────────────────────────────────────────────────

def _mark_done(db: firestore.Client, job_id: str, output_gcs_path: str) -> None:
    db.collection(FIRESTORE_COLLECTION).document(job_id).update({
        "status": "done",
        "finished_at": SERVER_TIMESTAMP,
        "output_gcs_path": output_gcs_path,
    })


def _mark_error(db: firestore.Client, job_id: str, message: str) -> None:
    db.collection(FIRESTORE_COLLECTION).document(job_id).update({
        "status": "error",
        "finished_at": SERVER_TIMESTAMP,
        "error_message": message,
    })


# ── Traitement d'un job ───────────────────────────────────────────────────────

def _sanitize_filename(s: str, max_len: int = 50) -> str:
    return re.sub(r'[^\w\-]', '_', s).strip('_')[:max_len]


def _process_job(db: firestore.Client, job_id: str, job: dict) -> None:
    from transcriber import run_pipeline  # noqa: PLC0415 — import lazy (torch/whisperx lourds)
    logger.info("Traitement du job %s (%s)", job_id, job.get("original_filename"))

    gcs_path: str = job["audio_gcs_path"]
    original_filename: str = job["original_filename"]
    email: str = job["email"]
    model_name: str = job.get("model_name", "large-v3")
    meeting_subject: str = job.get("meeting_subject", "")
    meeting_date: str = job.get("meeting_date", "")[:10]
    meeting_attendees: list = job.get("meeting_attendees", [])
    allow_corpus: bool = job.get("allow_corpus", True)

    _, _, bucket_name, blob_name = gcs_path.split("/", 3)

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_dir_path = Path(tmp_dir)

        suffix = Path(blob_name).suffix
        audio_path = tmp_dir_path / f"audio{suffix}"
        _gcs().bucket(bucket_name).blob(blob_name).download_to_filename(str(audio_path))
        logger.info("Audio téléchargé : %s", audio_path)

        result = run_pipeline(
            input_path=audio_path,
            hf_token=HF_TOKEN,
            temp_dir=tmp_dir_path,
            model_name=model_name,
            progress_cb=lambda msg, pct: logger.info("[%d%%] %s", pct, msg),
        )

        md_content = format_as_markdown(result, original_filename, meeting_attendees=meeting_attendees)
        if meeting_subject and meeting_date:
            md_filename = f"{meeting_date}_{_sanitize_filename(meeting_subject)}_{job_id[:8]}.md"
        else:
            md_filename = f"{job_id[:8]}_transcription.md"

        out_blob_name = f"jobs/{job_id}/{md_filename}"
        _gcs().bucket(GCS_OUTPUT_BUCKET).blob(out_blob_name).upload_from_string(
            md_content.encode("utf-8"),
            content_type="text/markdown",
        )
        output_gcs_path = f"gs://{GCS_OUTPUT_BUCKET}/{out_blob_name}"
        logger.info("Transcription uploadée : %s", output_gcs_path)

    _mark_done(db, job_id, output_gcs_path)

    send_transcription(
        to_email=email,
        original_filename=original_filename,
        md_content=md_content,
        md_filename=md_filename,
        meeting_subject=meeting_subject,
        meeting_date=meeting_date,
    )
    logger.info("Job %s terminé, email envoyé à %s.", job_id, email)

    if not allow_corpus:
        logger.info("Job %s — utilisateur a refusé la conservation, corpus.json non écrit.", job_id)
        return

    try:
        def _to_json_safe(obj):
            if isinstance(obj, dict):
                return {k: _to_json_safe(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_to_json_safe(v) for v in obj]
            if hasattr(obj, "item"):   # numpy scalar → Python natif
                return obj.item()
            if hasattr(obj, "tolist"):  # numpy array → list Python
                return obj.tolist()
            return obj

        corpus = {
            "job_id": job_id,
            "email": email,
            "meeting_subject": meeting_subject,
            "meeting_date": meeting_date,
            "meeting_attendees": meeting_attendees,
            "original_filename": original_filename,
            "audio_duration": result.get("audio_duration", 0.0),
            "language": result.get("language", ""),
            "model_name": result.get("model", model_name),
            "md_content": md_content,
            "segments": _to_json_safe(result.get("segments", [])),
            "speaker_map": _build_speaker_map(result.get("segments", [])),
            "gcs_audio_path": gcs_path,
            "gcs_output_path": output_gcs_path,
            "processing_time": result.get("processing_time", 0.0),
        }
        corpus_blob = f"jobs/{job_id}/corpus.json"
        _gcs().bucket(GCS_OUTPUT_BUCKET).blob(corpus_blob).upload_from_string(
            json.dumps(corpus, ensure_ascii=False),
            content_type="application/json",
        )
        logger.info("corpus.json écrit dans GCS : gs://%s/%s", GCS_OUTPUT_BUCKET, corpus_blob)
    except Exception:
        logger.warning("Écriture corpus.json échouée pour job %s — non bloquant.", job_id, exc_info=True)


# ── FastAPI ───────────────────────────────────────────────────────────────────

app = FastAPI()


class JobRequest(BaseModel):
    job_id: str


@app.get("/")
def health():
    return {"status": "ok"}


@app.post("/process")
def process(req: JobRequest):
    db = _db()
    doc_ref = db.collection(FIRESTORE_COLLECTION).document(req.job_id)
    doc = doc_ref.get()

    if not doc.exists:
        raise HTTPException(status_code=404, detail=f"Job {req.job_id} introuvable")

    job = doc.to_dict()
    status = job.get("status")

    if status in ("done", "error", "processing"):
        logger.info("Job %s déjà en statut '%s' — ignoré.", req.job_id, status)
        return {"status": status}

    doc_ref.update({"status": "processing", "started_at": SERVER_TIMESTAMP})

    try:
        _process_job(db, req.job_id, job)
        return {"status": "done"}
    except Exception as exc:
        logger.exception("Erreur traitement job %s", req.job_id)
        _mark_error(db, req.job_id, str(exc))
        raise HTTPException(status_code=500, detail=str(exc))


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
