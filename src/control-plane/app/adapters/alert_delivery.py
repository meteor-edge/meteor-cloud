"""Sends service alerts straight from the control plane: email, Telegram, Slack and webhooks.

On purpose not through the rule processor, which delivers device alerts: it may be the
service that failed.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.guarded_http import AddressNotAllowedError, guarded_post, url_host
from app.ports.alert_delivery import DeliveryError, ServiceMessage

TIMEOUT_SECONDS = 10.0
TELEGRAM_API_URL = "https://api.telegram.org"


class DirectAlertDelivery:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def can_email(self) -> bool:
        return bool(self._settings.alert_smtp_host and self._settings.alert_smtp_from)

    def send(self, kind: str, target: dict[str, Any], message: ServiceMessage) -> str | None:
        if kind == "email":
            return self._email(target["recipients"], message)
        if kind == "telegram":
            base = (self._settings.alert_telegram_api_url or TELEGRAM_API_URL).rstrip("/")
            # The operator chose this host, so it may be a private one.
            own = frozenset({url_host(base)}) if self._settings.alert_telegram_api_url else frozenset()
            payload = {"chat_id": target["chat_id"], "text": message.text}
            self._post(f"{base}/bot{target['secret']}/sendMessage", payload, allowed_private_hosts=own)
        elif kind == "slack":
            self._post(target["url"], {"text": message.text})
        else:
            self._post(target["url"], {"text": message.text, **message.data})
        return None

    def _post(self, url: str, payload: dict[str, Any], *, allowed_private_hosts: frozenset[str] = frozenset()) -> None:
        # Errors never quote the URL: for Slack and Telegram it is the credential.
        try:
            with guarded_post(
                url,
                body=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "MeteorCloud"},
                deadline=time.monotonic() + TIMEOUT_SECONDS,
                allowed_private_hosts=allowed_private_hosts,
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

    def _email(self, recipients: list[str], message: ServiceMessage) -> str | None:
        settings = self._settings
        if not self.can_email():
            raise DeliveryError("This installation has no mail server (RULES_SMTP_HOST and RULES_SMTP_FROM).")
        tls = settings.alert_smtp_tls.lower() or "starttls"
        if tls not in {"starttls", "tls", "none"}:
            raise DeliveryError("RULES_SMTP_TLS must be starttls, tls or none.")
        if tls == "none" and settings.alert_smtp_username:
            raise DeliveryError("The mail password is not sent without encryption (RULES_SMTP_TLS).")
        mail = EmailMessage()
        mail["From"] = settings.alert_smtp_from
        mail["To"] = ", ".join(recipients)
        mail["Subject"] = message.subject
        mail.set_content(message.text)
        context = ssl.create_default_context()
        client: smtplib.SMTP | None = None
        try:
            address = (settings.alert_smtp_host, _port(settings.alert_smtp_port))
            if tls == "tls":
                client = smtplib.SMTP_SSL(*address, timeout=TIMEOUT_SECONDS, context=context)
            else:
                client = smtplib.SMTP(*address, timeout=TIMEOUT_SECONDS)
            if tls == "starttls":
                client.starttls(context=context)
            if settings.alert_smtp_username:
                client.login(settings.alert_smtp_username, self._smtp_password())
            refused = client.send_message(mail)
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            raise DeliveryError(f"The mail server did not take the message ({type(exc).__name__}).") from exc
        finally:
            # The message is sent or not by now; a failed goodbye changes nothing.
            if client is not None:
                with contextlib.suppress(OSError, smtplib.SMTPException):
                    client.quit()
        return f"The mail server refused {', '.join(sorted(refused))}." if refused else None

    def _smtp_password(self) -> str:
        path = self._settings.alert_smtp_password_file
        if self._settings.alert_smtp_password or not path:
            return self._settings.alert_smtp_password
        return Path(path).read_text(encoding="utf-8").strip()


def _port(value: str) -> int:
    """A number or a service name such as submission."""
    if not value:
        return 587
    return int(value) if value.isdigit() else socket.getservbyname(value, "tcp")
