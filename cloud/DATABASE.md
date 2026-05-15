# Base de données PostgreSQL — `stt_reunion`

VM OVH `docker-sandbox` · PostgreSQL 17 · écoute `localhost:5432` uniquement

---

## Table `transcriptions`

Une ligne par transcription terminée. Alimentée par `corpus_importer.py` (cron toutes les minutes) qui lit les `corpus.json` déposés dans GCS par le worker Cloud Run.

### Schéma

| Colonne | Type | Nullable | Description |
|---------|------|----------|-------------|
| `job_id` | `text` | NOT NULL — PK | UUID du job (identique à Firestore) |
| `email` | `text` | NOT NULL | Email du demandeur (`X-Forwarded-Email` oauth2-proxy) |
| `meeting_subject` | `text` | nullable | Sujet de la réunion (calendrier Microsoft) |
| `meeting_date` | `date` | nullable | Date de la réunion (YYYY-MM-DD) |
| `meeting_attendees` | `text[]` | nullable | Noms des participants extraits de Graph API |
| `original_filename` | `text` | NOT NULL | Nom du fichier audio uploadé |
| `audio_duration` | `double precision` | nullable | Durée audio en secondes |
| `language` | `text` | nullable | Langue détectée par WhisperX (ex. `fr`) |
| `model_name` | `text` | nullable | Modèle Whisper utilisé (ex. `large-v3`) |
| `md_content` | `text` | NOT NULL | Contenu Markdown complet de la transcription |
| `segments` | `jsonb` | NOT NULL (défaut `[]`) | Segments WhisperX bruts avec timestamps et speaker |
| `speaker_map` | `jsonb` | NOT NULL (défaut `{}`) | Correspondance `SPEAKER_XX` → `Intervenant N` |
| `gcs_audio_path` | `text` | nullable | Chemin GCS du fichier audio source |
| `gcs_output_path` | `text` | nullable | Chemin GCS du fichier Markdown généré |
| `processing_time` | `double precision` | nullable | Temps de traitement en secondes |
| `created_at` | `timestamptz` | NOT NULL | Horodatage d'insertion (défaut `now()`) |
| `processed_at` | `timestamptz` | NOT NULL | Horodatage de traitement (défaut `now()`) |

### Index

| Nom | Type | Colonne |
|-----|------|---------|
| `transcriptions_pkey` | PRIMARY KEY btree | `job_id` |
| `idx_transcriptions_email` | btree | `email` |
| `idx_transcriptions_meeting_date` | btree | `meeting_date` |
| `idx_transcriptions_segments` | GIN | `segments` |

---

## Structure des colonnes JSONB

### `segments` — `jsonb` (array)

Array de segments produits par WhisperX après diarisation pyannote.

```json
[
  {
    "start": 0.0,
    "end": 2.34,
    "text": " 15 heures.",
    "speaker": "SPEAKER_00",
    "words": [
      { "word": "15", "start": 0.12, "end": 0.45, "score": 0.98 },
      { "word": "heures.", "start": 0.48, "end": 0.92, "score": 0.97 }
    ]
  }
]
```

| Champ | Type | Description |
|-------|------|-------------|
| `start` | float | Début du segment en secondes |
| `end` | float | Fin du segment en secondes |
| `text` | string | Texte transcrit (avec espace initial WhisperX) |
| `speaker` | string | Identifiant pyannote (`SPEAKER_00`, `SPEAKER_01`…) |
| `words` | array | Alignement mot par mot (optionnel selon modèle) |

### `speaker_map` — `jsonb` (object)

Correspondance construite par ordre de première prise de parole.

```json
{
  "SPEAKER_00": "Intervenant 1",
  "SPEAKER_01": "Intervenant 2"
}
```

---

## Requêtes utiles

```sql
-- Dernières transcriptions
SELECT job_id, email, language, audio_duration, processed_at
FROM transcriptions
ORDER BY processed_at DESC LIMIT 10;

-- Lire le Markdown complet d'une transcription
SELECT md_content FROM transcriptions WHERE job_id = 'JOB_ID';

-- Extrait des dernières transcriptions
SELECT job_id, email, left(md_content, 500) AS extrait
FROM transcriptions ORDER BY processed_at DESC LIMIT 5;

-- Voir les segments d'un job
SELECT segments FROM transcriptions WHERE job_id = 'JOB_ID';

-- Voir le speaker_map d'un job
SELECT speaker_map FROM transcriptions WHERE job_id = 'JOB_ID';

-- Recherche full-text dans le contenu Markdown
SELECT job_id, email, meeting_date
FROM transcriptions
WHERE md_content ILIKE '%mot-clé%';

-- Recherche dans les segments (GIN index)
SELECT job_id FROM transcriptions
WHERE segments @> '[{"speaker": "SPEAKER_00"}]';

-- Stats par email
SELECT email, count(*) AS nb, sum(audio_duration)/60 AS minutes_total
FROM transcriptions
GROUP BY email ORDER BY nb DESC;
```

---

## Pipeline d'alimentation

```
Worker Cloud Run GPU
  └─ transcription terminée
       ├─ écrit  gs://stt-outputs-stt-reunion/jobs/{job_id}/{date}_{subject}_{id}.md
       └─ écrit  gs://stt-outputs-stt-reunion/jobs/{job_id}/corpus.json

corpus_importer.py  (cron * * * * * sur docker-sandbox)
  └─ liste tous les corpus.json dans GCS
       └─ pour chaque job_id absent de PostgreSQL
            └─ INSERT INTO transcriptions … ON CONFLICT DO NOTHING
```

Le `corpus.json` contient exactement les mêmes champs que la table — il est le format intermédiaire entre le worker GCP et la base OVH.
