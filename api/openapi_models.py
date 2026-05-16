from __future__ import annotations

from asset_allocation_contracts.strategy import UniversePreviewResponse as SharedUniversePreviewResponse
from asset_allocation_contracts.strategy import UniverseDefinition as SharedUniverseDefinition
from pydantic import BaseModel, ConfigDict, Field

from core.strategy_engine import StrategyConfig as SharedStrategyConfig


class StrategyConfigOutput(SharedStrategyConfig):
    model_config = ConfigDict(title="StrategyConfig-Output")


class UniverseDefinitionOutput(SharedUniverseDefinition):
    model_config = ConfigDict(title="UniverseDefinition-Output")


class UniversePreviewResponse(SharedUniversePreviewResponse):
    model_config = ConfigDict(title="UniversePreviewResponse")


class ProviderCallbackUrlResponse(BaseModel):
    callback_url: str = Field(min_length=1)

