import os
from typing import Any

import firebase_admin
from firebase_admin import credentials, firestore

from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


def init_firestore_client(settings: Settings) -> Any | None:
    """Initialize Firestore client if credentials are configured; return None in local dev."""
    cred_path = settings.firebase_credentials_path
    if not cred_path and not settings.firebase_project_id:
        log.info("firebase_not_configured_using_redis_only")
        return None

    try:
        if not firebase_admin._apps:
            if cred_path and os.path.isfile(cred_path):
                cred = credentials.Certificate(cred_path)
                firebase_admin.initialize_app(cred)
            else:
                firebase_admin.initialize_app(
                    options={"projectId": settings.firebase_project_id}
                )
        client = firestore.client()
        log.info("firebase_firestore_connected")
        return client
    except Exception as exc:  # noqa: BLE001
        log.error("firebase_init_failed", error=str(exc))
        return None
