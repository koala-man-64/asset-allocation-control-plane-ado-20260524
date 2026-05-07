"""Shared Schwab OAuth token storage backed by the repo's blob/ADLS client."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator, Mapping

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobLeaseClient

from core.blob_storage import BlobStorageClient
from schwab.client import SchwabOAuthTokens


DEFAULT_TOKEN_CONTAINER = "schwab-oauth"
DEFAULT_TOKEN_BLOB_NAME = "tokens.json"


class TokenStoreError(RuntimeError):
    """Base error for Schwab token store failures."""


class TokenStoreConfigurationError(TokenStoreError):
    """Raised when token-store storage configuration is incomplete."""


class TokenStoreLeaseError(TokenStoreError):
    """Raised when the token blob lease cannot be acquired."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _coerce_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _format_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _coerce_utc(value).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: object, *, field_name: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise TokenStoreError(f"Schwab token store field {field_name!r} is required.")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise TokenStoreError(f"Schwab token store field {field_name!r} is not a valid ISO timestamp.") from exc
    return _coerce_utc(parsed)


def _parse_optional_datetime(value: object, *, field_name: str) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    return _parse_datetime(value, field_name=field_name)


def _required_str(payload: Mapping[str, Any], field_name: str) -> str:
    value = str(payload.get(field_name) or "").strip()
    if not value:
        raise TokenStoreError(f"Schwab token store field {field_name!r} is required.")
    return value


@dataclass(frozen=True)
class StoredTokens:
    access_token: str
    refresh_token: str
    id_token: str
    token_type: str
    scope: str
    expires_in: int
    obtained_at: datetime
    refresh_token_obtained_at: datetime
    last_warning_sent_at: datetime | None = None

    @staticmethod
    def from_oauth_tokens(
        tokens: SchwabOAuthTokens,
        *,
        obtained_at: datetime,
        refresh_token_obtained_at: datetime,
        last_warning_sent_at: datetime | None = None,
    ) -> "StoredTokens":
        return StoredTokens(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            id_token=tokens.id_token,
            token_type=tokens.token_type,
            scope=tokens.scope,
            expires_in=int(tokens.expires_in or 0),
            obtained_at=_coerce_utc(obtained_at),
            refresh_token_obtained_at=_coerce_utc(refresh_token_obtained_at),
            last_warning_sent_at=_coerce_utc(last_warning_sent_at) if last_warning_sent_at else None,
        )

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "StoredTokens":
        obtained_at = _parse_datetime(payload.get("obtained_at"), field_name="obtained_at")
        refresh_obtained_at = _parse_datetime(
            payload.get("refresh_token_obtained_at"),
            field_name="refresh_token_obtained_at",
        )
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError) as exc:
            raise TokenStoreError("Schwab token store field 'expires_in' must be an integer.") from exc

        return StoredTokens(
            access_token=_required_str(payload, "access_token"),
            refresh_token=_required_str(payload, "refresh_token"),
            id_token=str(payload.get("id_token") or ""),
            token_type=str(payload.get("token_type") or ""),
            scope=str(payload.get("scope") or ""),
            expires_in=expires_in,
            obtained_at=obtained_at,
            refresh_token_obtained_at=refresh_obtained_at,
            last_warning_sent_at=_parse_optional_datetime(
                payload.get("last_warning_sent_at"),
                field_name="last_warning_sent_at",
            ),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
            "token_type": self.token_type,
            "scope": self.scope,
            "expires_in": int(self.expires_in or 0),
            "obtained_at": _format_datetime(self.obtained_at),
            "refresh_token_obtained_at": _format_datetime(self.refresh_token_obtained_at),
            "last_warning_sent_at": _format_datetime(self.last_warning_sent_at),
        }

    def to_oauth_tokens(self) -> SchwabOAuthTokens:
        payload = {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
            "token_type": self.token_type,
            "scope": self.scope,
            "expires_in": self.expires_in,
        }
        return SchwabOAuthTokens.from_payload(payload)

    @property
    def access_expires_at(self) -> datetime:
        return self.obtained_at + timedelta(seconds=max(0, int(self.expires_in or 0)))

    @property
    def refresh_expires_at(self) -> datetime:
        return self.refresh_token_obtained_at + timedelta(days=7)

    def with_oauth_tokens(self, tokens: SchwabOAuthTokens, *, obtained_at: datetime) -> "StoredTokens":
        refresh_token = tokens.refresh_token or self.refresh_token
        refresh_obtained_at = (
            _coerce_utc(obtained_at)
            if tokens.refresh_token and tokens.refresh_token != self.refresh_token
            else self.refresh_token_obtained_at
        )
        return replace(
            self,
            access_token=tokens.access_token,
            refresh_token=refresh_token,
            id_token=tokens.id_token,
            token_type=tokens.token_type,
            scope=tokens.scope,
            expires_in=int(tokens.expires_in or 0),
            obtained_at=_coerce_utc(obtained_at),
            refresh_token_obtained_at=refresh_obtained_at,
        )

    def with_last_warning_sent_at(self, value: datetime | None) -> "StoredTokens":
        return replace(self, last_warning_sent_at=_coerce_utc(value) if value else None)


class TokenStoreLease:
    def __init__(self, store: "TokenStore", lease: BlobLeaseClient) -> None:
        self._store = store
        self._lease = lease

    def load(self) -> StoredTokens | None:
        return self._store._load_unlocked()

    def save_stored(self, tokens: StoredTokens) -> None:
        self._store._write_unlocked(tokens, lease=self._lease)

    def save(
        self,
        tokens: SchwabOAuthTokens,
        *,
        obtained_at: datetime,
        refresh_token_obtained_at: datetime,
        last_warning_sent_at: datetime | None = None,
    ) -> None:
        self.save_stored(
            StoredTokens.from_oauth_tokens(
                tokens,
                obtained_at=obtained_at,
                refresh_token_obtained_at=refresh_token_obtained_at,
                last_warning_sent_at=last_warning_sent_at,
            )
        )

    def clear(self) -> None:
        self._store._clear_unlocked(lease=self._lease)


class TokenStore:
    def __init__(
        self,
        *,
        account_name: str | None = None,
        container: str | None = None,
        blob_name: str | None = None,
        connection_string: str | None = None,
        client: BlobStorageClient | None = None,
    ) -> None:
        self.container = container or os.environ.get("SCHWAB_TOKEN_STORE_CONTAINER") or DEFAULT_TOKEN_CONTAINER
        self.blob_name = blob_name or os.environ.get("SCHWAB_TOKEN_STORE_BLOB_NAME") or DEFAULT_TOKEN_BLOB_NAME
        self.connection_string = connection_string or os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        self.account_name = account_name or os.environ.get("AZURE_STORAGE_ACCOUNT_NAME")
        if client is None and not (self.connection_string or self.account_name):
            raise TokenStoreConfigurationError(
                "AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_NAME is required for the Schwab token store."
            )
        self._client = client or BlobStorageClient(
            account_name=self.account_name,
            connection_string=self.connection_string,
            container_name=self.container,
            ensure_container_exists=False,
        )

    def load(self) -> StoredTokens | None:
        return self._load_unlocked()

    def save(
        self,
        tokens: SchwabOAuthTokens,
        *,
        obtained_at: datetime,
        refresh_token_obtained_at: datetime,
        last_warning_sent_at: datetime | None = None,
    ) -> None:
        with self.locked() as locked:
            locked.save(
                tokens,
                obtained_at=obtained_at,
                refresh_token_obtained_at=refresh_token_obtained_at,
                last_warning_sent_at=last_warning_sent_at,
            )

    def save_stored(self, tokens: StoredTokens) -> None:
        with self.locked() as locked:
            locked.save_stored(tokens)

    def clear(self) -> None:
        with self.locked() as locked:
            locked.clear()

    @contextmanager
    def locked(self, *, duration: int = 30) -> Iterator[TokenStoreLease]:
        blob_client = self._blob_client()
        self._ensure_blob_exists(blob_client)
        lease = BlobLeaseClient(blob_client)
        try:
            lease.acquire(lease_duration=duration)
        except AzureError as exc:
            raise TokenStoreLeaseError("Could not acquire Schwab token-store lease.") from exc
        try:
            yield TokenStoreLease(self, lease)
        finally:
            try:
                lease.release()
            except AzureError:
                pass

    def _blob_client(self) -> Any:
        return self._client.container_client.get_blob_client(self.blob_name)

    def _ensure_blob_exists(self, blob_client: Any) -> None:
        try:
            blob_client.upload_blob(b"", overwrite=False)
        except ResourceExistsError:
            return
        except AzureError as exc:
            raise TokenStoreError("Could not initialize Schwab token-store blob.") from exc

    def _load_unlocked(self) -> StoredTokens | None:
        blob_client = self._blob_client()
        try:
            payload = blob_client.download_blob().readall()
        except ResourceNotFoundError:
            return None
        except AzureError as exc:
            raise TokenStoreError("Could not read Schwab token-store blob.") from exc

        if not payload:
            return None
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TokenStoreError("Schwab token-store blob does not contain valid JSON.") from exc
        if not isinstance(decoded, Mapping):
            raise TokenStoreError("Schwab token-store blob must contain a JSON object.")
        return StoredTokens.from_json(decoded)

    def _write_unlocked(self, tokens: StoredTokens, *, lease: BlobLeaseClient) -> None:
        data = json.dumps(tokens.to_json(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            self._blob_client().upload_blob(data, overwrite=True, lease=lease)
        except AzureError as exc:
            raise TokenStoreError("Could not write Schwab token-store blob.") from exc

    def _clear_unlocked(self, *, lease: BlobLeaseClient) -> None:
        try:
            self._blob_client().upload_blob(b"", overwrite=True, lease=lease)
        except AzureError as exc:
            raise TokenStoreError("Could not clear Schwab token-store blob.") from exc


__all__ = [
    "DEFAULT_TOKEN_BLOB_NAME",
    "DEFAULT_TOKEN_CONTAINER",
    "StoredTokens",
    "TokenStore",
    "TokenStoreConfigurationError",
    "TokenStoreError",
    "TokenStoreLease",
    "TokenStoreLeaseError",
]
