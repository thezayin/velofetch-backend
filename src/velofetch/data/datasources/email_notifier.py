import httpx

from velofetch.utils.config import Settings
from velofetch.utils.logger import get_logger

log = get_logger(__name__)


async def send_contact_alert_email(
    settings: Settings,
    *,
    reference_id: str,
    sender_name: str,
    sender_email: str,
    message: str,
) -> bool:
    """Send an admin email notification via Resend API when configured."""
    if not (settings.resend_api_key and settings.admin_alert_email):
        return False

    payload = {
        "from": "VeloFetch <onboarding@resend.dev>",
        "to": [settings.admin_alert_email],
        "subject": f"[VeloFetch Contact] {reference_id} from {sender_name}",
        "text": (
            f"Reference ID: {reference_id}\n"
            f"From: {sender_name} <{sender_email}>\n\n"
            f"Message:\n{message}"
        ),
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            log.info("contact_alert_email_sent", reference_id=reference_id)
            return True
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "contact_alert_email_failed", reference_id=reference_id, error=str(exc)
        )
        return False
