"""Email notifications for Schwab OAuth operator actions."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


class EmailConfigurationError(RuntimeError):
    """Raised when SMTP notification settings are incomplete."""


class EmailNotifier:
    def __init__(
        self,
        from_address: str | None = None,
        to_address: str | None = None,
        app_password: str | None = None,
        *,
        host: str = "smtp.gmail.com",
        port: int = 587,
    ) -> None:
        self.from_address = (from_address or os.environ.get("GMAIL_FROM_ADDRESS") or "").strip()
        self.to_address = (to_address or os.environ.get("SCHWAB_REAUTH_NOTIFY_TO") or "").strip()
        self.app_password = (app_password or os.environ.get("GMAIL_APP_PASSWORD") or "").strip()
        self.host = str(host or "smtp.gmail.com")
        self.port = int(port)

        missing = [
            name
            for name, value in (
                ("GMAIL_FROM_ADDRESS", self.from_address),
                ("SCHWAB_REAUTH_NOTIFY_TO", self.to_address),
                ("GMAIL_APP_PASSWORD", self.app_password),
            )
            if not value
        ]
        if missing:
            raise EmailConfigurationError(f"Missing email notification setting(s): {', '.join(missing)}.")

    def send_auth_link(self, authorize_url: str) -> None:
        self._send(
            subject="Schwab auth link (expires soon)",
            body=(
                "Open this Schwab authorization link on the laptop running the bootstrap listener:\n\n"
                f"{authorize_url}\n"
            ),
        )

    def send_account_operations_auth_link(self, authorize_url: str) -> None:
        self._send(
            subject="Schwab Account Operations auth link (expires soon)",
            body=(
                "Open this Schwab authorization link to reconnect the control-plane session:\n\n"
                f"{authorize_url}\n\n"
                "After Schwab redirects back to the control plane, refresh Account Operations discovery."
            ),
        )

    def send_reauth_warning(self, hours_remaining: int) -> None:
        hours = max(0, int(hours_remaining))
        self._send(
            subject=f"Schwab refresh token expires in {hours}h",
            body=(
                f"The Schwab refresh token expires in about {hours} hour(s).\n\n"
                "Run `python -m schwab.bootstrap_token` on the operator laptop and complete Schwab consent."
            ),
        )

    def _send(self, *, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self.from_address
        message["To"] = self.to_address
        message["Subject"] = subject
        message.set_content(body)

        with smtplib.SMTP(self.host, self.port) as smtp:
            smtp.starttls()
            smtp.login(self.from_address, self.app_password)
            smtp.sendmail(self.from_address, [self.to_address], message.as_string())


__all__ = ["EmailConfigurationError", "EmailNotifier"]
