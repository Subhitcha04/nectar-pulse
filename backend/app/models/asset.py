from datetime import date

from sqlalchemy import Boolean, Date, Float, ForeignKey, String
from sqlalchemy.dialects.mysql import INTEGER, SMALLINT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Metric(Base):
    __tablename__ = "metrics"
    id: Mapped[int] = mapped_column(SMALLINT(unsigned=True), primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    canonical_unit: Mapped[str] = mapped_column(String(20))


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id"))
    parent_asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    asset_ref: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    asset_type: Mapped[str] = mapped_column(String(20))
    make: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(60))
    install_date: Mapped[date] = mapped_column(Date)
    location: Mapped[str] = mapped_column(String(120))
    criticality: Mapped[str] = mapped_column(String(20), default="normal")
    status: Mapped[str] = mapped_column(String(20), default="active")
    rated_power_kw: Mapped[float | None] = mapped_column(Float, nullable=True)


class AssetTypeProfile(Base):
    __tablename__ = "asset_type_profiles"
    asset_type: Mapped[str] = mapped_column(String(20), primary_key=True)
    metric_id: Mapped[int] = mapped_column(ForeignKey("metrics.id"), primary_key=True)
    valid_min: Mapped[float] = mapped_column(Float)
    valid_max: Mapped[float] = mapped_column(Float)
    expected_interval_s: Mapped[int] = mapped_column(INTEGER, default=60)
    is_counter: Mapped[bool] = mapped_column(Boolean, default=False)


class ChannelMapping(Base):
    __tablename__ = "channel_mappings"
    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    vendor: Mapped[str] = mapped_column(String(40))
    raw_tag: Mapped[str] = mapped_column(String(80))
    metric_id: Mapped[int] = mapped_column(ForeignKey("metrics.id"))
    unit_in: Mapped[str] = mapped_column(String(20))
    factor: Mapped[float] = mapped_column(Float, default=1.0)
    offset_val: Mapped[float] = mapped_column(Float, default=0.0)  # canonical = raw*factor + offset_val
