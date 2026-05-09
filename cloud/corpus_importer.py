#!/usr/bin/env python3
"""
corpus_importer.py
------------------
Lit les corpus.json déposés dans GCS par le worker Cloud Run
et les insère dans PostgreSQL (localhost, base stt_reunion).
À lancer en cron : * * * * * /usr/bin/python3 /opt/stt/corpus_importer.py
"""
import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv
import psycopg2
import psycopg2.extras
from google.cloud import storage

load_dotenv(Path(__file__).parent / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("/var/log/corpus_importer.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)

GCS_OUTPUT_BUCKET = os.getenv("GCS_OUTPUT_BUCKET", "stt-outputs-stt-reunion")
DB_PARAMS = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
    "dbname": os.getenv("DB_NAME", "stt_reunion"),
    "user": os.getenv("DB_USER", "stt_worker"),
    "password": os.getenv("DB_PASSWORD", ""),
}
CREDENTIALS_PATH = os.getenv(
    "GOOGLE_APPLICATION_CREDENTIALS",
    "/opt/stt/stt-corpus-reader.json",
)


@contextmanager
def _get_connection():
    conn = psycopg2.connect(**DB_PARAMS)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _already_imported(job_id: str) -> bool:
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM transcriptions WHERE job_id = %s", (job_id,))
            return cur.fetchone() is not None


def _insert(data: dict) -> None:
    sql = """
        INSERT INTO transcriptions (
            job_id, email, meeting_subject, meeting_date, meeting_attendees,
            original_filename, audio_duration, language, model_name,
            md_content, segments, speaker_map, gcs_audio_path, gcs_output_path,
            processing_time, created_at, processed_at
        ) VALUES (
            %(job_id)s, %(email)s, %(meeting_subject)s, %(meeting_date)s, %(meeting_attendees)s,
            %(original_filename)s, %(audio_duration)s, %(language)s, %(model_name)s,
            %(md_content)s, %(segments)s, %(speaker_map)s, %(gcs_audio_path)s, %(gcs_output_path)s,
            %(processing_time)s, NOW(), NOW()
        )
        ON CONFLICT (job_id) DO NOTHING
    """
    params = {
        **data,
        "meeting_subject": data.get("meeting_subject") or None,
        "meeting_date": data.get("meeting_date") or None,
        "segments": psycopg2.extras.Json(data.get("segments", [])),
        "speaker_map": psycopg2.extras.Json(data.get("speaker_map", {})),
    }
    with _get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def main():
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = CREDENTIALS_PATH
    gcs = storage.Client()
    bucket = gcs.bucket(GCS_OUTPUT_BUCKET)

    blobs = list(bucket.list_blobs(match_glob="jobs/*/corpus.json"))
    if not blobs:
        return

    logger.info("%d corpus.json trouvé(s)", len(blobs))
    for blob in blobs:
        job_id = blob.name.split("/")[1]
        if _already_imported(job_id):
            continue
        try:
            data = json.loads(blob.download_as_text())
            _insert(data)
            logger.info("Importé : job_id=%s", job_id)
        except Exception:
            logger.exception("Erreur import job_id=%s", job_id)


if __name__ == "__main__":
    main()
