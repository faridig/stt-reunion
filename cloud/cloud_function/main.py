"""
cloud_function/main.py
----------------------
Cloud Function HTTP déclenchée par Cloud Tasks.
Démarre la VM GPU stt-gpu-vm si elle est éteinte.
Répond 200 immédiatement (Cloud Tasks n'attend pas la fin de la transcription).
"""

import logging
import os

import functions_framework
from google.cloud import compute_v1

logger = logging.getLogger(__name__)

GCP_PROJECT = os.getenv("GCP_PROJECT", "stt-reunion")
VM_NAME = os.getenv("VM_NAME", "stt-gpu-vm")
VM_ZONE = os.getenv("VM_ZONE", "europe-west3-b")

# Statuts GCP où la VM peut être démarrée
_STARTABLE_STATUSES = {"TERMINATED", "STOPPED"}


@functions_framework.http
def start_vm(request):
    """Point d'entrée HTTP de la Cloud Function."""
    try:
        client = compute_v1.InstancesClient()
        instance = client.get(project=GCP_PROJECT, zone=VM_ZONE, instance=VM_NAME)
        status = instance.status

        logger.info("Statut VM %s : %s", VM_NAME, status)

        if status in _STARTABLE_STATUSES:
            client.start(project=GCP_PROJECT, zone=VM_ZONE, instance=VM_NAME)
            logger.info("Démarrage de la VM %s lancé.", VM_NAME)
            return ("VM starting", 200)

        logger.info("VM %s déjà active (statut : %s), rien à faire.", VM_NAME, status)
        return (f"VM already {status.lower()}", 200)

    except Exception as exc:
        logger.exception("Erreur lors du démarrage de la VM : %s", exc)
        # On retourne 200 pour éviter un retry Cloud Tasks sur une erreur non récupérable.
        # Les erreurs sont loggées dans Cloud Logging.
        return (f"Error: {exc}", 200)
