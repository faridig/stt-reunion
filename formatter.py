"""
formatter.py
------------
Génère la sortie Markdown structurée à partir du résultat du pipeline WhisperX.
Format des segments : **[HH:MM:SS] Intervenant N :** texte…
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _seconds_to_hms(seconds: float) -> str:
    """
    Convertit un nombre de secondes en chaîne HH:MM:SS.

    Parameters
    ----------
    seconds : float
        Temps en secondes.

    Returns
    -------
    str
        Chaîne formatée, ex. '01:23:45'.
    """
    td = timedelta(seconds=int(seconds))
    total_seconds = int(td.total_seconds())
    h = total_seconds // 3600
    m = (total_seconds % 3600) // 60
    s = total_seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def _duration_label(seconds: float) -> str:
    """
    Retourne une durée lisible, ex. '1h 23min 45s'.

    Parameters
    ----------
    seconds : float
        Durée totale en secondes.

    Returns
    -------
    str
        Chaîne humainement lisible.
    """
    h = int(seconds) // 3600
    m = (int(seconds) % 3600) // 60
    s = int(seconds) % 60
    parts = []
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}min")
    parts.append(f"{s}s")
    return " ".join(parts)


def _build_speaker_map(segments: list[dict[str, Any]]) -> dict[str, str]:
    """
    Construit un dictionnaire SPEAKER_XX → Intervenant N en respectant
    l'ordre d'apparition dans la réunion.

    Parameters
    ----------
    segments : list[dict]
        Liste des segments WhisperX (chaque segment doit avoir une clé 'speaker').

    Returns
    -------
    dict[str, str]
        Ex. {'SPEAKER_00': 'Intervenant 1', 'SPEAKER_02': 'Intervenant 2'}
    """
    seen: dict[str, str] = {}
    counter = 1
    for seg in segments:
        raw = seg.get("speaker", "SPEAKER_00")
        if raw not in seen:
            seen[raw] = f"Intervenant {counter}"
            counter += 1
    return seen


def _clean_text(text: str) -> str:
    """
    Nettoie le texte transcrit (espaces multiples, ponctuation collée…).

    Parameters
    ----------
    text : str
        Texte brut issu de WhisperX.

    Returns
    -------
    str
        Texte nettoyé.
    """
    text = text.strip()
    text = re.sub(r" {2,}", " ", text)
    return text


# ---------------------------------------------------------------------------
# Formatage principal
# ---------------------------------------------------------------------------

def format_as_markdown(
    pipeline_result: dict[str, Any],
    filename: str,
    meeting_attendees: list[str] | None = None,
) -> str:
    """
    Génère le contenu Markdown complet de la transcription.

    Structure produite :
    - En-tête (titre, date, fichier, durée, modèle)
    - Légende des intervenants
    - Corps de la transcription (segments horodatés par intervenant)
    - Section métadonnées techniques

    Format de chaque ligne :
        **[HH:MM:SS] Intervenant N :** texte du segment…

    Parameters
    ----------
    pipeline_result : dict
        Résultat du pipeline WhisperX (clés : segments, language,
        audio_duration, processing_time, device, model, source_file).
    filename : str
        Nom du fichier audio source (pour l'en-tête).

    Returns
    -------
    str
        Contenu Markdown complet prêt à être écrit dans un fichier .md.
    """
    segments: list[dict[str, Any]] = pipeline_result.get("segments", [])
    audio_duration: float = pipeline_result.get("audio_duration", 0.0)
    processing_time: float = pipeline_result.get("processing_time", 0.0)
    device: str = pipeline_result.get("device", "cpu")
    model_name: str = pipeline_result.get("model", "large-v3")
    language: str = pipeline_result.get("language", "fr")

    now = datetime.now()
    date_str = now.strftime("%d/%m/%Y à %H:%M")

    speaker_map = _build_speaker_map(segments)
    speaker_count = len(speaker_map)

    lines: list[str] = []

    # ── En-tête ─────────────────────────────────────────────────────────────
    lines.append(f"# Transcription — {filename}")
    lines.append("")
    lines.append(f"**Date de génération :** {date_str}")
    lines.append(f"**Fichier source :** `{filename}`")
    lines.append(f"**Durée de la réunion :** {_duration_label(audio_duration)}")
    lines.append(f"**Langue détectée :** {language.upper()}")
    lines.append(f"**Nombre d'intervenants détectés :** {speaker_count}")
    lines.append("")

    if meeting_attendees:
        names = ", ".join(f"**{n}**" for n in meeting_attendees)
        lines.append(
            f"> Cette réunion a réuni les participants suivants (source : calendrier Microsoft) : {names}. "
            f"Dans la transcription ci-dessous, les intervenants sont numérotés par ordre de première prise de parole "
            f"(Intervenant 1, Intervenant 2…). "
            f"Ces identifiants sont à rapprocher des noms réels pour toute analyse, attribution ou résumé."
        )
        lines.append("")

    # ── Légende des intervenants ─────────────────────────────────────────────
    lines.append("## Intervenants")
    lines.append("")
    for raw_id, label in speaker_map.items():
        lines.append(f"- **{label}** (identifiant interne : `{raw_id}`)")
    lines.append("")

    # ── Transcription ────────────────────────────────────────────────────────
    lines.append("## Transcription")
    lines.append("")

    if not segments:
        lines.append("*Aucun segment détecté.*")
    else:
        prev_speaker: str | None = None
        for seg in segments:
            raw_speaker = seg.get("speaker", "SPEAKER_00")
            label = speaker_map.get(raw_speaker, "Intervenant ?")
            start_ts = _seconds_to_hms(seg.get("start", 0.0))
            text = _clean_text(seg.get("text", ""))

            if not text:
                continue

            # Saut de ligne entre changements d'intervenant pour la lisibilité
            if prev_speaker is not None and raw_speaker != prev_speaker:
                lines.append("")

            lines.append(f"**[{start_ts}] {label} :** {text}")
            prev_speaker = raw_speaker

    lines.append("")

    # ── Métadonnées techniques ───────────────────────────────────────────────
    lines.append("---")
    lines.append("")
    lines.append("## Métadonnées techniques")
    lines.append("")
    lines.append(f"| Paramètre | Valeur |")
    lines.append(f"|-----------|--------|")
    lines.append(f"| Modèle Whisper | `{model_name}` |")
    lines.append(f"| Device | `{device}` |")
    lines.append(f"| Temps de traitement | {_duration_label(processing_time)} |")
    lines.append(f"| Durée audio | {_duration_label(audio_duration)} |")
    lines.append(
        f"| Ratio traitement/durée | {(processing_time / audio_duration * 100):.1f}% |"
        if audio_duration > 0
        else "| Ratio traitement/durée | N/A |"
    )
    lines.append("")
    lines.append(
        "*Généré automatiquement par l'application de transcription NxtFood.*"
    )

    return "\n".join(lines)
