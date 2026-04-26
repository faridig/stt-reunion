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

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.office365.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER)


def send_transcription(
    to_email: str,
    original_filename: str,
    md_content: str,
    md_filename: str,
) -> None:
    """
    Envoie la transcription par email avec le .md en pièce jointe.

    Parameters
    ----------
    to_email : str
        Adresse email du destinataire.
    original_filename : str
        Nom du fichier audio source (affiché dans le corps du mail).
    md_content : str
        Contenu du fichier Markdown à joindre.
    md_filename : str
        Nom du fichier .md en pièce jointe.
    """
    if not SMTP_USER or not SMTP_PASSWORD:
        raise ValueError("SMTP_USER et SMTP_PASSWORD doivent être définis.")

    msg = MIMEMultipart()
    msg["From"] = SMTP_FROM
    msg["To"] = to_email
    msg["Subject"] = f"Transcription prête — {original_filename}"

    body = (
        f"Bonjour,\n\n"
        f"Votre transcription est disponible en pièce jointe.\n\n"
        f"Fichier source : {original_filename}\n\n"
        f"NxtFood STT\n"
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
