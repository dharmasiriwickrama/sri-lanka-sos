"""SQLite ORM models for application metadata, auth, API keys, datasets, rasters, jobs, and audit logs."""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db_sqlite import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    organization: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    subscriptions: Mapped[list["Subscription"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    api_keys: Mapped[list["ApiKey"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    saved_locations: Mapped[list["SavedLocation"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="free")
    rate_limit_per_min: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    daily_quota: Mapped[int] = mapped_column(Integer, nullable=False, default=5000)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped["User"] = relationship(back_populates="subscriptions")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), nullable=False, default="read:all")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped["User"] = relationship(back_populates="api_keys")


class SavedLocation(Base):
    __tablename__ = "saved_locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    district: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ds_division: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped["User"] = relationship(back_populates="saved_locations")


class UserPreference(Base):
    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    temp_unit: Mapped[str] = mapped_column(String(8), nullable=False, default="C")
    default_layers_json: Mapped[str] = mapped_column(Text, nullable=False, default='["districts","rainfall_24h"]')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(160), nullable=False)
    license: Mapped[str] = mapped_column(String(160), nullable=False)
    native_resolution_m: Mapped[int] = mapped_column(Integer, nullable=False)
    temporal_resolution: Mapped[str] = mapped_column(String(64), nullable=False)
    crs: Mapped[str] = mapped_column(String(32), nullable=False, default="EPSG:4326")
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    freshness_status: Mapped[str] = mapped_column(String(32), nullable=False, default="fresh")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    raster_assets: Mapped[list["RasterAsset"]] = relationship(back_populates="dataset", cascade="all, delete-orphan")


class RasterAsset(Base):
    __tablename__ = "raster_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True, nullable=False)
    storage_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    asset_type: Mapped[str] = mapped_column(String(32), nullable=False, default="cog")
    crs: Mapped[str] = mapped_column(String(32), nullable=False, default="EPSG:4326")
    bbox_json: Mapped[str] = mapped_column(Text, nullable=False, default="[79.5,5.85,81.95,9.90]")
    resolution_m: Mapped[int] = mapped_column(Integer, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    qc_status: Mapped[str] = mapped_column(String(32), nullable=False, default="passed")

    dataset: Mapped["Dataset"] = relationship(back_populates="raster_assets")


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    dataset_slug: Mapped[str | None] = mapped_column(String(80), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(32), index=True, nullable=False, default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    records_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class AlertConfiguration(Base):
    __tablename__ = "alert_configurations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("saved_locations.id", ondelete="SET NULL"), nullable=True)
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    threshold_value: Mapped[float] = mapped_column(Float, nullable=False)
    comparison_op: Mapped[str] = mapped_column(String(8), nullable=False, default=">=")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ApiUsageLog(Base):
    __tablename__ = "api_usage_logs"
    __table_args__ = (Index("ix_api_usage_endpoint_created", "endpoint", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), index=True, nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    method: Mapped[str] = mapped_column(String(12), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    resource_type: Mapped[str] = mapped_column(String(80), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)


class SystemConfig(Base):
    __tablename__ = "system_config"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class FloodFieldReport(Base):
    """Live crowdsourced ground-truth verification ('Is It Flooding Here?') for continuous model calibration."""
    __tablename__ = "flood_field_reports"
    __table_args__ = (Index("ix_field_reports_created_district", "created_at", "district"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gn_code: Mapped[str] = mapped_column(String(64), index=True, nullable=False, default="")
    gn_division: Mapped[str] = mapped_column(String(140), nullable=False, default="")
    ds_division: Mapped[str] = mapped_column(String(140), nullable=False, default="")
    district: Mapped[str] = mapped_column(String(80), index=True, nullable=False, default="")
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    hand_30m_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    hazard_type: Mapped[str] = mapped_column(String(40), nullable=False, default="river_flood")
    depth_class: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    depth_label: Mapped[str] = mapped_column(String(80), nullable=False)
    estimated_depth_m: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    note: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    reporter_name: Mapped[str] = mapped_column(String(64), nullable=False, default="Citizen Observer")
    photo_data_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirm_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    dispute_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matched_reach_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    matched_gauge: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model_predicted_stage: Mapped[str] = mapped_column(String(48), nullable=False, default="Normal")
    model_gn_flash_level: Mapped[str] = mapped_column(String(32), nullable=False, default="Low")
    model_agreement: Mapped[str] = mapped_column(String(48), nullable=False, default="true_negative")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
