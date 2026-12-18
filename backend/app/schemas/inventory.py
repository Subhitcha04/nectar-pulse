from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class BuildingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    community_id: int
    name: str
    timezone: str


class AssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    building_id: int
    parent_asset_id: int | None
    asset_ref: str
    name: str
    asset_type: str
    make: str
    model: str
    install_date: date
    location: str
    criticality: str
    status: str
    rated_power_kw: float | None


AssetType = Literal["chiller", "pump", "ahu", "generator", "elevator"]


class AssetIn(BaseModel):
    building_id: int = Field(ge=1)
    parent_asset_id: int | None = Field(None, ge=1)
    asset_ref: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=120)
    asset_type: AssetType
    make: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=60)
    install_date: date
    location: str = Field(min_length=1, max_length=120)
    criticality: Literal["normal", "life_critical"] = "normal"
    rated_power_kw: float | None = Field(None, gt=0, le=100000)


class AssetPatch(BaseModel):
    """Every field optional. asset_ref and asset_type are fixed after creation: the simulator, CSV files and
    the vendor tag mappings all identify the asset by them."""
    name: str | None = Field(None, min_length=2, max_length=120)
    make: str | None = Field(None, min_length=1, max_length=60)
    model: str | None = Field(None, min_length=1, max_length=60)
    location: str | None = Field(None, min_length=1, max_length=120)
    criticality: Literal["normal", "life_critical"] | None = None
    status: Literal["active", "decommissioned"] | None = None
    rated_power_kw: float | None = Field(None, gt=0, le=100000)
    parent_asset_id: int | None = Field(None, ge=1)
