"""
notifier.py
-----------
Envoi d'email via Outlook SMTP (smtp.office365.com).
Le fichier .md est joint en pièce jointe.
"""

import logging
import os
import smtplib
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger(__name__)

SMTP_HOST     = os.getenv("SMTP_HOST", "smtp.office365.com")
SMTP_PORT     = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER     = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM     = os.getenv("SMTP_FROM", SMTP_USER)
NOTIFY_EMAIL  = os.getenv("NOTIFY_EMAIL", "")  # destinataire fixe — remplace to_email si défini


def send_transcription(
    to_email: str,
    original_filename: str,
    md_content: str,
    md_filename: str,
    meeting_subject: str = "",
    meeting_date: str = "",
) -> None:
    if not SMTP_USER or not SMTP_PASSWORD:
        raise ValueError("SMTP_USER et SMTP_PASSWORD doivent être définis.")

    recipient = NOTIFY_EMAIL or to_email

    msg = MIMEMultipart()
    msg["From"] = SMTP_FROM
    msg["To"] = recipient
    if meeting_subject:
        msg["Subject"] = f"Votre réunion « {meeting_subject} » du {meeting_date} a été transcrite"
    else:
        msg["Subject"] = f"Votre enregistrement a été transcrit — {original_filename}"

    instructions = (
        f"Pour générer le compte rendu structuré :\n"
        f"  1. Ouvrez votre projet Claude (claude.ai)\n"
        f"  2. Uploadez le fichier joint dans la conversation\n"
        f"  3. Utilisez le skill /meeting-transcript-analysis\n"
    )

    if meeting_subject:
        body = (
            f"Bonjour,\n\n"
            f"La transcription de votre réunion « {meeting_subject} » du {meeting_date} "
            f"est disponible en pièce jointe.\n\n"
            f"{instructions}\n"
            f"Farid\n"
        )
    else:
        body = (
            f"Bonjour,\n\n"
            f"La transcription de votre enregistrement est disponible en pièce jointe.\n\n"
            f"{instructions}\n"
            f"Farid\n"
        )
    msg.attach(MIMEText(body, "plain", "utf-8"))

    attachment = MIMEBase("text", "markdown")
    attachment.set_payload(md_content.encode("utf-8"))
    encoders.encode_base64(attachment)
    attachment.add_header(
        "Content-Disposition",
        "attachment",
        filename=md_filename,
    )
    msg.attach(attachment)

    logger.info("Envoi email à %s (fichier : %s)", to_email, md_filename)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(msg)
    logger.info("Email envoyé avec succès à %s", to_email)
