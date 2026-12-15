from datetime import date

from pydantic import BaseModel, ConfigDict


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
