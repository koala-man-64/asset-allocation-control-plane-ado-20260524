from __future__ import annotations

from schwab.notify_email import EmailNotifier


class _SMTP:
    instances: list["_SMTP"] = []

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.calls: list[tuple[str, object]] = []
        _SMTP.instances.append(self)

    def __enter__(self) -> "_SMTP":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def starttls(self) -> None:
        self.calls.append(("starttls", None))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", (user, password)))

    def sendmail(self, from_addr: str, to_addrs: list[str], message: str) -> None:
        self.calls.append(("sendmail", (from_addr, to_addrs, message)))


def test_email_notifier_sends_auth_link_with_starttls(monkeypatch) -> None:
    _SMTP.instances.clear()
    monkeypatch.setattr("schwab.notify_email.smtplib.SMTP", _SMTP)

    notifier = EmailNotifier("from@example.com", "to@example.com", "app-password")
    notifier.send_auth_link("https://schwab.example/auth")

    smtp = _SMTP.instances[0]
    assert smtp.host == "smtp.gmail.com"
    assert smtp.port == 587
    assert smtp.calls[0] == ("starttls", None)
    assert smtp.calls[1] == ("login", ("from@example.com", "app-password"))
    assert smtp.calls[2][0] == "sendmail"
    assert "Schwab auth link" in smtp.calls[2][1][2]
    assert "https://schwab.example/auth" in smtp.calls[2][1][2]


def test_email_notifier_sends_account_operations_auth_link(monkeypatch) -> None:
    _SMTP.instances.clear()
    monkeypatch.setattr("schwab.notify_email.smtplib.SMTP", _SMTP)

    notifier = EmailNotifier("from@example.com", "to@example.com", "app-password")
    notifier.send_account_operations_auth_link("https://schwab.example/auth")

    smtp = _SMTP.instances[0]
    assert smtp.calls[2][0] == "sendmail"
    message = smtp.calls[2][1][2]
    assert "Schwab Account Operations auth link" in message
    assert "https://schwab.example/auth" in message
    assert "control plane" in message
    assert "discovery" in message
