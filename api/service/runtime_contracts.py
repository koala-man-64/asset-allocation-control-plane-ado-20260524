from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator

AuthProvider = Literal["disabled", "oidc", "password"]
AuthSessionMode = Literal["bearer", "cookie"]
NonNegativeCount = Annotated[int, Field(ge=0, strict=True)]


def _normalize_scopes(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.replace(",", " ").strip()
        return [scope for scope in normalized.split() if scope]
    if isinstance(value, (list, tuple, set)):
        scopes: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if text:
                scopes.append(text)
        return scopes
    text = str(value).strip()
    return [text] if text else []


class UiRuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    apiBaseUrl: str = Field(default="/api", min_length=1)
    authSessionMode: AuthSessionMode = "bearer"
    authProvider: AuthProvider = "disabled"
    oidcEnabled: bool = False
    authRequired: bool = False
    oidcAuthority: str | None = None
    oidcClientId: str | None = None
    oidcScopes: list[str] = Field(default_factory=list)
    oidcRedirectUri: str | None = None
    oidcPostLogoutRedirectUri: str | None = None
    oidcAudience: list[str] = Field(default_factory=list)

    @field_validator("oidcScopes", "oidcAudience", mode="before")
    @classmethod
    def normalize_scopes(cls, value: Any) -> list[str]:
        return _normalize_scopes(value)


class ResultsReconcileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dryRun: StrictBool
    rankingDirtyCount: NonNegativeCount
    rankingNoopCount: NonNegativeCount
    canonicalEnqueuedCount: NonNegativeCount
    canonicalUpToDateCount: NonNegativeCount
    canonicalSkippedCount: NonNegativeCount
    publicationSignalsProcessedCount: NonNegativeCount
    publicationSignalsErrorCount: NonNegativeCount
    errorCount: NonNegativeCount
    errors: list[StrictStr]
