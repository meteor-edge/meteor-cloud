"""Sends service alerts straight from the control plane: email, Telegram, Slack and webhooks.

On purpose not through the rule processor, which delivers device alerts: it may be the
service that failed.
"""

from __future__ import annotations

import http.client
import json
import smtplib
import ssl
import time
from email.message import EmailMessage
from typing import Any

from app.core.config import Settings
from app.core.guarded_http import AddressNotAllowedError, guarded_post
from app.ports.alert_delivery import DeliveryError, ServiceMessage

TIMEOUT_SECONDS = 10.0


class DirectAlertDelivery:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def can_email(self) -> bool:
        return bool(self._settings.alert_smtp_host and self._settings.alert_smtp_from)

    def send(self, kind: str, target: dict[str, Any], message: ServiceMessage) -> None:
        if kind == "email":
            self._email(target["recipients"], message)
        elif kind == "telegram":
            url = f"https://api.telegram.org/bot{target['secret']}/sendMessage"
            self._post(url, {"chat_id": target["chat_id"], "text": message.text})
        elif kind == "slack":
            self._post(target["url"], {"text": message.text})
        else:
            self._post(target["url"], {"text": message.text, **message.data})

    def _post(self, url: str, payload: dict[str, Any]) -> None:
        # Errors never quote the URL: for Slack and Telegram it is the credential.
        try:
            with guarded_post(
                url,
                body=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "MeteorCloud"},
                deadline=time.monotonic() + TIMEOUT_SECONDS,
                allowed_private_hosts=frozenset(),
            ) as response:
                status = response.status
        except AddressNotAllowedError as exc:
            raise DeliveryError("The address must be public and use https.") from exc
        except TimeoutError as exc:
            raise DeliveryError("The receiver did not answer in time.") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise DeliveryError("The receiver could not be reached.") from exc
        if not 200 <= status < 300:
            raise DeliveryError(f"The receiver answered with HTTP {status}.")

    def _email(self, recipients: list[str], message: ServiceMessage) -> None:
        settings = self._settings
        if not self.can_email():
            raise DeliveryError("This installation has no mail server (RULES_SMTP_HOST and RULES_SMTP_FROM).")
        if settings.alert_smtp_tls == "none" and settings.alert_smtp_username:
            raise DeliveryError("The mail password is not sent without encryption (RULES_SMTP_TLS).")
        mail = EmailMessage()
        mail["From"] = settings.alert_smtp_from
        mail["To"] = ", ".join(recipients)
        mail["Subject"] = message.subject
        mail.set_content(message.text)
        address = (settings.alert_smtp_host, settings.alert_smtp_port)
        context = ssl.create_default_context()
        try:
            if settings.alert_smtp_tls == "tls":
                client: smtplib.SMTP = smtplib.SMTP_SSL(*address, timeout=TIMEOUT_SECONDS, context=context)
            else:
                client = smtplib.SMTP(*address, timeout=TIMEOUT_SECONDS)
            with client:
                if settings.alert_smtp_tls == "starttls":
                    client.starttls(context=context)
                if settings.alert_smtp_username:
                    client.login(settings.alert_smtp_username, settings.alert_smtp_password)
                refused = client.send_message(mail)
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            raise DeliveryError(f"The mail server did not take the message ({type(exc).__name__}).") from exc
        if refused:
            raise DeliveryError(f"The mail server refused {', '.join(sorted(refused))}.")
