"""Durable E*TRADE OAuth state backed by the repo's blob/ADLS client."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Iterator, Literal, Mapping

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobLeaseClient

from core.blob_storage import BlobStorageClient


ETradeEnvironment = Literal["sandbox", "live"]

DEFAULT_TOKEN_CONTAINER = "etrade-oauth"
DEFAULT_TOKEN_BLOB_NAME = "tokens.json"
SCHEMA_VERSION = 1
_SUPPORTED_ENVIRONMENTS = {"sandbox", "live"}


class ETradeTokenStoreError(RuntimeError):
    """Base error for E*TRADE token-store failures."""


class ETradeTokenStoreConfigurationError(ETradeTokenStoreError):
    """Raised when token-store storage configuration is incomplete."""


class ETradeTokenStoreLeaseError(ETradeTokenStoreError):
    """Raised when the token blob lease cannot be acquired."""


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
        raise ETradeTokenStoreError(f"E*TRADE token store field {field_name!r} is required.")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ETradeTokenStoreError(f"E*TRADE token store field {field_name!r} is not a valid ISO timestamp.") from exc
    return _coerce_utc(parsed)


def _parse_optional_datetime(value: object, *, field_name: str) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    return _parse_datetime(value, field_name=field_name)


def _required_str(payload: Mapping[str, Any], field_name: str) -> str:
    value = str(payload.get(field_name) or "").strip()
    if not value:
        raise ETradeTokenStoreError(f"E*TRADE token store field {field_name!r} is required.")
    return value


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value or "").strip()
    return text or None


def _parse_bool(value: object, *, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    raise ETradeTokenStoreError(f"E*TRADE token store field {field_name!r} must be a boolean.")


def _environment(value: object) -> ETradeEnvironment:
    text = str(value or "").strip().lower()
    if text not in _SUPPORTED_ENVIRONMENTS:
        raise ETradeTokenStoreError(f"E*TRADE token store environment={value!r} is not supported.")
    return text  # type: ignore[return-value]


@dataclass(frozen=True)
class StoredPendingAuth:
    environment: ETradeEnvironment
    request_token: str
    request_token_secret: str
    authorize_url: str
    callback_confirmed: bool
    created_at: datetime
    expires_at: datetime
    email_authorization_id_hash: str | None = None
    email_authorization_expires_at: datetime | None = None
    email_authorization_used_at: datetime | None = None
    email_sent_at: datetime | None = None
    email_to: str | None = None
    email_sent_count: int = 0

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "StoredPendingAuth":
        try:
            email_sent_count = int(payload.get("email_sent_count") or 0)
        except (TypeError, ValueError) as exc:
            raise ETradeTokenStoreError("E*TRADE token store field 'email_sent_count' must be an integer.") from exc
        return StoredPendingAuth(
            environment=_environment(payload.get("environment")),
            request_token=_required_str(payload, "request_token"),
            request_token_secret=_required_str(payload, "request_token_secret"),
            authorize_url=_required_str(payload, "authorize_url"),
            callback_confirmed=_parse_bool(payload.get("callback_confirmed"), field_name="callback_confirmed"),
            created_at=_parse_datetime(payload.get("created_at"), field_name="created_at"),
            expires_at=_parse_datetime(payload.get("expires_at"), field_name="expires_at"),
            email_authorization_id_hash=_optional_str(payload.get("email_authorization_id_hash")),
            email_authorization_expires_at=_parse_optional_datetime(
                payload.get("email_authorization_expires_at"),
                field_name="email_authorization_expires_at",
            ),
            email_authorization_used_at=_parse_optional_datetime(
                payload.get("email_authorization_used_at"),
                field_name="email_authorization_used_at",
            ),
            email_sent_at=_parse_optional_datetime(payload.get("email_sent_at"), field_name="email_sent_at"),
            email_to=_optional_str(payload.get("email_to")),
            email_sent_count=email_sent_count,
        )

    def to_json(self) -> dict[str, Any]:
        payload = {
            "environment": self.environment,
            "request_token": self.request_token,
            "request_token_secret": self.request_token_secret,
            "authorize_url": self.authorize_url,
            "callback_confirmed": self.callback_confirmed,
            "created_at": _format_datetime(self.created_at),
            "expires_at": _format_datetime(self.expires_at),
        }
        if self.email_authorization_id_hash:
            payload["email_authorization_id_hash"] = self.email_authorization_id_hash
        if self.email_authorization_expires_at is not None:
            payload["email_authorization_expires_at"] = _format_datetime(self.email_authorization_expires_at)
        if self.email_authorization_used_at is not None:
            payload["email_authorization_used_at"] = _format_datetime(self.email_authorization_used_at)
        if self.email_sent_at is not None:
            payload["email_sent_at"] = _format_datetime(self.email_sent_at)
        if self.email_to:
            payload["email_to"] = self.email_to
        if self.email_sent_count:
            payload["email_sent_count"] = self.email_sent_count
        return payload


@dataclass(frozen=True)
class StoredBrokerSession:
    environment: ETradeEnvironment
    access_token: str
    access_token_secret: str
    created_at: datetime
    expires_at: datetime
    last_activity_at: datetime
    renewed_at: datetime | None = None

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "StoredBrokerSession":
        return StoredBrokerSession(
            environment=_environment(payload.get("environment")),
            access_token=_required_str(payload, "access_token"),
            access_token_secret=_required_str(payload, "access_token_secret"),
            created_at=_parse_datetime(payload.get("created_at"), field_name="created_at"),
            expires_at=_parse_datetime(payload.get("expires_at"), field_name="expires_at"),
            last_activity_at=_parse_datetime(payload.get("last_activity_at"), field_name="last_activity_at"),
            renewed_at=_parse_optional_datetime(payload.get("renewed_at"), field_name="renewed_at"),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "access_token": self.access_token,
            "access_token_secret": self.access_token_secret,
            "created_at": _format_datetime(self.created_at),
            "expires_at": _format_datetime(self.expires_at),
            "last_activity_at": _format_datetime(self.last_activity_at),
            "renewed_at": _format_datetime(self.renewed_at),
        }


@dataclass(frozen=True)
class StoredETradeOAuthState:
    pending: dict[ETradeEnvironment, StoredPendingAuth]
    sessions: dict[ETradeEnvironment, StoredBrokerSession]
    schema_version: int = SCHEMA_VERSION

    @staticmethod
    def empty() -> "StoredETradeOAuthState":
        return StoredETradeOAuthState(pending={}, sessions={})

    @staticmethod
    def from_json(payload: Mapping[str, Any]) -> "StoredETradeOAuthState":
        try:
            schema_version = int(payload.get("schema_version") or 0)
        except (TypeError, ValueError) as exc:
            raise ETradeTokenStoreError("E*TRADE token store schema_version must be an integer.") from exc
        if schema_version != SCHEMA_VERSION:
            raise ETradeTokenStoreError(
                f"E*TRADE token store schema_version={schema_version!r} is not supported."
            )

        pending_payload = payload.get("pending") or {}
        sessions_payload = payload.get("sessions") or {}
        if not isinstance(pending_payload, Mapping) or not isinstance(sessions_payload, Mapping):
            raise ETradeTokenStoreError("E*TRADE token store pending and sessions fields must be JSON objects.")

        pending: dict[ETradeEnvironment, StoredPendingAuth] = {}
        for key, value in pending_payload.items():
            if not isinstance(value, Mapping):
                raise ETradeTokenStoreError("E*TRADE pending auth entries must be JSON objects.")
            entry = StoredPendingAuth.from_json(value)
            environment = _environment(key)
            if entry.environment != environment:
                raise ETradeTokenStoreError("E*TRADE pending auth environment key does not match payload.")
            pending[environment] = entry

        sessions: dict[ETradeEnvironment, StoredBrokerSession] = {}
        for key, value in sessions_payload.items():
            if not isinstance(value, Mapping):
                raise ETradeTokenStoreError("E*TRADE session entries must be JSON objects.")
            entry = StoredBrokerSession.from_json(value)
            environment = _environment(key)
            if entry.environment != environment:
                raise ETradeTokenStoreError("E*TRADE session environment key does not match payload.")
            sessions[environment] = entry

        return StoredETradeOAuthState(pending=pending, sessions=sessions, schema_version=schema_version)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "pending": {
                environment: entry.to_json()
                for environment, entry in sorted(self.pending.items())
            },
            "sessions": {
                environment: entry.to_json()
                for environment, entry in sorted(self.sessions.items())
            },
        }

    def without_expired(self, now: datetime) -> "StoredETradeOAuthState":
        current = _coerce_utc(now)
        pending = {
            environment: entry
            for environment, entry in self.pending.items()
            if entry.expires_at > current
        }
        sessions = {
            environment: entry
            for environment, entry in self.sessions.items()
            if entry.expires_at > current
        }
        if pending == self.pending and sessions == self.sessions:
            return self
        return StoredETradeOAuthState(pending=pending, sessions=sessions, schema_version=self.schema_version)


class ETradeTokenStoreLease:
    def __init__(self, store: "ETradeTokenStore", lease: BlobLeaseClient) -> None:
        self._store = store
        self._lease = lease

    def load(self) -> StoredETradeOAuthState:
        return self._store._load_unlocked()

    def save_state(self, state: StoredETradeOAuthState) -> None:
        self._store._write_unlocked(state, lease=self._lease)

    def clear(self) -> None:
        self._store._clear_unlocked(lease=self._lease)


class ETradeTokenStore:
    def __init__(
        self,
        *,
        account_name: str | None = None,
        container: str | None = None,
        blob_name: str | None = None,
        connection_string: str | None = None,
        client: BlobStorageClient | None = None,
    ) -> None:
        self.container = container or os.environ.get("ETRADE_TOKEN_STORE_CONTAINER") or DEFAULT_TOKEN_CONTAINER
        self.blob_name = blob_name or os.environ.get("ETRADE_TOKEN_STORE_BLOB_NAME") or DEFAULT_TOKEN_BLOB_NAME
        self.connection_string = connection_string or os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        self.account_name = account_name or os.environ.get("AZURE_STORAGE_ACCOUNT_NAME")
        if client is None and not (self.connection_string or self.account_name):
            raise ETradeTokenStoreConfigurationError(
                "AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_NAME is required for the E*TRADE token store."
            )
        self._client = client or BlobStorageClient(
            account_name=self.account_name,
            connection_string=self.connection_string,
            container_name=self.container,
            ensure_container_exists=False,
        )

    def load(self) -> StoredETradeOAuthState:
        return self._load_unlocked()

    def save_state(self, state: StoredETradeOAuthState) -> None:
        with self.locked() as locked:
            locked.save_state(state)

    def clear(self) -> None:
        with self.locked() as locked:
            locked.clear()

    def purge_expired(self, *, now: datetime) -> StoredETradeOAuthState:
        with self.locked() as locked:
            state = locked.load()
            purged = state.without_expired(now)
            if purged != state:
                locked.save_state(purged)
            return purged

    @contextmanager
    def locked(self, *, duration: int = 30) -> Iterator[ETradeTokenStoreLease]:
        blob_client = self._blob_client()
        self._ensure_blob_exists(blob_client)
        lease = BlobLeaseClient(blob_client)
        try:
            lease.acquire(lease_duration=duration)
        except AzureError as exc:
            raise ETradeTokenStoreLeaseError("Could not acquire E*TRADE token-store lease.") from exc
        try:
            yield ETradeTokenStoreLease(self, lease)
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
            raise ETradeTokenStoreError("Could not initialize E*TRADE token-store blob.") from exc

    def _load_unlocked(self) -> StoredETradeOAuthState:
        blob_client = self._blob_client()
        try:
            payload = blob_client.download_blob().readall()
        except ResourceNotFoundError:
            return StoredETradeOAuthState.empty()
        except AzureError as exc:
            raise ETradeTokenStoreError("Could not read E*TRADE token-store blob.") from exc

        if not payload:
            return StoredETradeOAuthState.empty()
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ETradeTokenStoreError("E*TRADE token-store blob does not contain valid JSON.") from exc
        if not isinstance(decoded, Mapping):
            raise ETradeTokenStoreError("E*TRADE token-store blob must contain a JSON object.")
        return StoredETradeOAuthState.from_json(decoded)

    def _write_unlocked(self, state: StoredETradeOAuthState, *, lease: BlobLeaseClient) -> None:
        data = json.dumps(state.to_json(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            self._blob_client().upload_blob(data, overwrite=True, lease=lease)
        except AzureError as exc:
            raise ETradeTokenStoreError("Could not write E*TRADE token-store blob.") from exc

    def _clear_unlocked(self, *, lease: BlobLeaseClient) -> None:
        try:
            self._blob_client().upload_blob(b"", overwrite=True, lease=lease)
        except AzureError as exc:
            raise ETradeTokenStoreError("Could not clear E*TRADE token-store blob.") from exc


__all__ = [
    "DEFAULT_TOKEN_BLOB_NAME",
    "DEFAULT_TOKEN_CONTAINER",
    "StoredBrokerSession",
    "StoredETradeOAuthState",
    "StoredPendingAuth",
    "ETradeTokenStore",
    "ETradeTokenStoreConfigurationError",
    "ETradeTokenStoreError",
    "ETradeTokenStoreLease",
    "ETradeTokenStoreLeaseError",
]
