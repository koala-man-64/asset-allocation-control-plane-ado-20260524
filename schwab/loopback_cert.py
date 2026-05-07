"""Self-signed certificate management for the local Schwab loopback listener."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path


class LoopbackCertError(RuntimeError):
    """Raised when the loopback certificate cannot be created."""


def _default_cert_dir() -> Path:
    if sys.platform.startswith("win"):
        root = os.environ.get("LOCALAPPDATA")
        if root:
            return Path(root) / "asset-allocation" / "schwab"
    return Path.home() / ".local" / "share" / "asset-allocation" / "schwab"


def _cert_is_fresh(cert_path: Path, key_path: Path, *, rotation_days: int, now: datetime) -> bool:
    if not cert_path.exists() or not key_path.exists():
        return False
    newest_allowed = now.timestamp() - (rotation_days * 24 * 60 * 60)
    return cert_path.stat().st_mtime >= newest_allowed and key_path.stat().st_mtime >= newest_allowed


def ensure_cert(*, rotation_days: int = 7, cert_dir: str | Path | None = None) -> tuple[Path, Path]:
    directory = Path(cert_dir) if cert_dir is not None else _default_cert_dir()
    cert_path = directory / "loopback_cert.pem"
    key_path = directory / "loopback_cert.key"
    now = datetime.now(UTC)

    if _cert_is_fresh(cert_path, key_path, rotation_days=rotation_days, now=now):
        return cert_path, key_path

    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:
        raise LoopbackCertError("Install the 'cryptography' package to generate the Schwab loopback certificate.") from exc

    directory.mkdir(parents=True, exist_ok=True)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=8))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .sign(private_key, hashes.SHA256())
    )

    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    try:
        key_path.chmod(0o600)
        cert_path.chmod(0o644)
    except OSError:
        pass
    return cert_path, key_path


__all__ = ["LoopbackCertError", "ensure_cert"]
