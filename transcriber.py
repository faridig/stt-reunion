"""
transcriber.py
--------------
Pipeline WhisperX complet : transcription → alignement → diarisation → fusion.
Conçu pour des réunions en français (jusqu'à 2h), avec callbacks de progression
pour l'interface Streamlit.
"""

import gc
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Optional

import torch
import whisperx
from whisperx.diarize import DiarizationPipeline
from pydub import AudioSegment

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------
ProgressCallback = Optional[Callable[[str, int], None]]
"""Callback(message, pourcentage) appelé pour mettre à jour la barre de progression."""


# ---------------------------------------------------------------------------
# Helpers internes
# ---------------------------------------------------------------------------

def _free_gpu_memory() -> None:
    """Libère la mémoire GPU entre les étapes du pipeline."""
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _detect_device() -> str:
    """Retourne 'cuda' si un GPU CUDA est disponible, sinon 'cpu'."""
    return "cuda" if torch.cuda.is_available() else "cpu"


def _compute_type_for_device(device: str) -> str:
    """
    Retourne le type de calcul optimal selon le device.
    GPU → float16 (rapide, ~10 GB VRAM pour large-v3).
    CPU → int8  (quantisé, acceptable en mémoire RAM).
    """
    return "float16" if device == "cuda" else "int8"


def _convert_to_wav(input_path: Path, temp_dir: Path) -> Path:
    """
    Convertit un fichier audio MP3 ou FLAC en WAV 16kHz mono,
    format attendu par WhisperX. Retourne le chemin du WAV résultant.

    Parameters
    ----------
    input_path : Path
        Fichier source (wav / mp3 / flac).
    temp_dir : Path
        Répertoire temporaire pour stocker le WAV converti.

    Returns
    -------
    Path
        Chemin du fichier WAV prêt à la transcription.
    """
    suffix = input_path.suffix.lower()
    if suffix == ".wav":
        return input_path  # Pas de conversion nécessaire

    logger.info("Conversion %s → WAV 16kHz mono…", input_path.name)
    audio = AudioSegment.from_file(str(input_path))
    audio = audio.set_frame_rate(16000).set_channels(1)

    wav_path = temp_dir / (input_path.stem + "_converted.wav")
    audio.export(str(wav_path), format="wav")
    logger.info("Fichier converti : %s", wav_path)
    return wav_path


# ---------------------------------------------------------------------------
# Étape 1 — Transcription
# ---------------------------------------------------------------------------

def transcribe_audio(
    audio_path: Path,
    *,
    model_name: str = "large-v3",
    language: str = "fr",
    batch_size: int = 16,
    progress_cb: ProgressCallback = None,
) -> tuple[dict[str, Any], Any, str]:
    """
    Charge le modèle WhisperX et transcrit le fichier audio.

    Parameters
    ----------
    audio_path : Path
        Chemin du fichier audio (WAV recommandé).
    model_name : str
        Nom du modèle Whisper (ex. 'large-v3').
    language : str
        Code de langue ISO 639-1 ('fr' pour le français).
    batch_size : int
        Nombre de chunks traités en parallèle (réduire si OOM GPU).
    progress_cb : ProgressCallback
        Fonction de progression optionnelle.

    Returns
    -------
    tuple
        (résultat_transcription, audio_tensor, device_utilisé)
    """
    device = _detect_device()
    compute_type = _compute_type_for_device(device)

    if progress_cb:
        progress_cb(f"Chargement du modèle {model_name} sur {device}…", 5)

    logger.info(
        "Chargement modèle %s | device=%s | compute_type=%s",
        model_name, device, compute_type,
    )

    model = whisperx.load_model(
        model_name,
        device,
        compute_type=compute_type,
        language=language,
    )

    if progress_cb:
        progress_cb("Chargement de l'audio…", 15)

    audio = whisperx.load_audio(str(audio_path))

    if progress_cb:
        progress_cb("Transcription en cours (cela peut prendre plusieurs minutes)…", 20)

    result = model.transcribe(audio, batch_size=batch_size, language=language)
    logger.info(
        "Transcription terminée : %d segments détectés.", len(result.get("segments", []))
    )

    # Libération mémoire avant l'étape d'alignement
    del model
    _free_gpu_memory()

    return result, audio, device


# ---------------------------------------------------------------------------
# Étape 2 — Alignement
# ---------------------------------------------------------------------------

def align_transcript(
    result: dict[str, Any],
    audio: Any,
    device: str,
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    """
    Aligne les mots sur la timeline audio pour obtenir des horodatages
    précis au niveau du mot (nécessaire pour la fusion avec la diarisation).

    Parameters
    ----------
    result : dict
        Résultat brut issu de ``transcribe_audio``.
    audio : Any
        Tensor audio retourné par ``whisperx.load_audio``.
    device : str
        Device utilisé ('cuda' ou 'cpu').
    progress_cb : ProgressCallback
        Fonction de progression optionnelle.

    Returns
    -------
    dict
        Résultat enrichi avec les timestamps par mot.
    """
    if progress_cb:
        progress_cb("Alignement des mots sur la timeline…", 45)

    language_code = result.get("language", "fr")
    logger.info("Chargement du modèle d'alignement pour la langue '%s'…", language_code)

    model_a, metadata = whisperx.load_align_model(
        language_code=language_code,
        device=device,
    )

    aligned = whisperx.align(
        result["segments"],
        model_a,
        metadata,
        audio,
        device,
        return_char_alignments=False,
    )

    del model_a
    _free_gpu_memory()

    logger.info("Alignement terminé.")
    return aligned


# ---------------------------------------------------------------------------
# Étape 3 — Diarisation
# ---------------------------------------------------------------------------

def diarize_audio(
    audio_path: Path,
    hf_token: str,
    device: str,
    diarization_model: str = "pyannote/speaker-diarization-community-1",
    progress_cb: ProgressCallback = None,
) -> Any:
    """
    Lance la diarisation via pyannote pour identifier les intervenants.
    Le nombre de locuteurs est détecté automatiquement.

    Parameters
    ----------
    audio_path : Path
        Chemin du fichier WAV.
    hf_token : str
        Token HuggingFace (doit avoir accès aux modèles pyannote).
    device : str
        Device ('cuda' ou 'cpu').
    diarization_model : str
        Modèle pyannote à utiliser. community-1 est le meilleur modèle gratuit.
    progress_cb : ProgressCallback
        Fonction de progression optionnelle.

    Returns
    -------
    Any
        Segments de diarisation (DataFrame pyannote).

    Raises
    ------
    RuntimeError
        Si le token HuggingFace est invalide ou si les licences pyannote
        n'ont pas été acceptées sur https://huggingface.co/pyannote/speaker-diarization-community-1
    """
    if progress_cb:
        progress_cb("Diarisation : identification des intervenants…", 60)

    if not hf_token or len(hf_token.strip()) < 10:
        raise ValueError(
            "Token HuggingFace invalide. "
            "Vérifiez votre token sur https://huggingface.co/settings/tokens"
        )

    logger.info("Lancement de la diarisation (%s)…", diarization_model)

    try:
        diarize_model = DiarizationPipeline(
            model_name=diarization_model,
            token=hf_token,
            device=device,
        )
    except Exception as exc:
        raise RuntimeError(
            "Impossible de charger le pipeline de diarisation. "
            "Vérifiez que vous avez accepté les licences sur :\n"
            "  - https://huggingface.co/pyannote/speaker-diarization-community-1\n"
            "  - https://huggingface.co/pyannote/segmentation-3.0\n"
            f"Erreur originale : {exc}"
        ) from exc

    # Détection automatique du nombre de locuteurs (pas de min/max imposés)
    diarize_segments = diarize_model(str(audio_path))
    logger.info("Diarisation terminée.")
    return diarize_segments


# ---------------------------------------------------------------------------
# Étape 4 — Fusion diarisation + transcription
# ---------------------------------------------------------------------------

def assign_speakers(
    aligned_result: dict[str, Any],
    diarize_segments: Any,
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    """
    Fusionne les résultats d'alignement et de diarisation pour attribuer
    un identifiant de locuteur à chaque segment et à chaque mot.

    Parameters
    ----------
    aligned_result : dict
        Résultat issu de ``align_transcript``.
    diarize_segments : Any
        Résultat issu de ``diarize_audio``.
    progress_cb : ProgressCallback
        Fonction de progression optionnelle.

    Returns
    -------
    dict
        Résultat final avec clé 'speaker' sur chaque segment et mot.
    """
    if progress_cb:
        progress_cb("Attribution des intervenants aux segments…", 80)

    result_with_speakers = whisperx.assign_word_speakers(
        diarize_segments,
        aligned_result,
    )
    logger.info("Attribution des locuteurs terminée.")
    return result_with_speakers


# ---------------------------------------------------------------------------
# Point d'entrée principal
# ---------------------------------------------------------------------------

def run_pipeline(
    input_path: Path,
    hf_token: str,
    temp_dir: Path,
    *,
    model_name: str = "large-v3",
    diarization_model: str = "pyannote/speaker-diarization-community-1",
    progress_cb: ProgressCallback = None,
) -> dict[str, Any]:
    """
    Exécute le pipeline complet WhisperX :
    conversion → transcription → alignement → diarisation → fusion.

    Parameters
    ----------
    input_path : Path
        Fichier audio d'entrée (wav, mp3, flac).
    hf_token : str
        Token HuggingFace pour pyannote.
    temp_dir : Path
        Répertoire temporaire pour les fichiers intermédiaires.
    model_name : str
        Nom du modèle Whisper à utiliser.
    progress_cb : ProgressCallback
        Callback de progression (message, pourcentage).

    Returns
    -------
    dict
        Résultat complet avec segments horodatés et intervenants identifiés.
        Structure : {
            "segments": [...],   # liste de segments avec speaker, start, end, text
            "language": "fr",
            "audio_duration": float,  # durée en secondes
            "processing_time": float,  # temps de traitement en secondes
            "device": str,
            "model": str,
        }
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    t_start = time.time()

    # Étape 0 — Conversion si nécessaire
    if progress_cb:
        progress_cb("Préparation du fichier audio…", 2)
    wav_path = _convert_to_wav(input_path, temp_dir)

    # Calcul durée audio
    audio_info = AudioSegment.from_wav(str(wav_path))
    audio_duration_s = len(audio_info) / 1000.0

    # Étape 1 — Transcription
    result, audio_tensor, device = transcribe_audio(
        wav_path,
        model_name=model_name,
        progress_cb=progress_cb,
    )

    # Étape 2 — Alignement
    aligned = align_transcript(result, audio_tensor, device, progress_cb=progress_cb)

    # Étape 3 — Diarisation
    diarize_segments = diarize_audio(
        wav_path, hf_token, device,
        diarization_model=diarization_model,
        progress_cb=progress_cb,
    )

    # Étape 4 — Fusion
    final_result = assign_speakers(aligned, diarize_segments, progress_cb=progress_cb)

    if progress_cb:
        progress_cb("Pipeline terminé !", 95)

    processing_time = time.time() - t_start
    logger.info("Temps de traitement total : %.1f s", processing_time)

    # Nettoyage du WAV temporaire converti (on garde l'original)
    if wav_path != input_path and wav_path.exists():
        wav_path.unlink()
        logger.debug("Fichier temporaire supprimé : %s", wav_path)

    return {
        **final_result,
        "audio_duration": audio_duration_s,
        "processing_time": processing_time,
        "device": device,
        "model": model_name,
        "source_file": input_path.name,
    }
