"""Centralized configuration and object-storage-ready path resolution."""
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LANKAWEATHER_", env_file=".env", extra="ignore")

    app_name: str = "Sri Lanka SOS — Multi-Hazard Intelligence Platform"
    app_version: str = "1.0.0"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    allow_public_refresh_endpoints: bool = True

    # Embedded storage roots (object-storage-ready abstraction)
    data_root: Path = PROJECT_ROOT / "data"
    sqlite_db_name: str = "lankaweather.db"
    duckdb_name: str = "lankaweather.duckdb"
    gpkg_name: str = "sri_lanka_vectors.gpkg"

    # Security (override LANKAWEATHER_JWT_SECRET in production)
    jwt_secret: str = "lankaweather-dev-secret-change-in-production-32bytes"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24

    # Rate limits
    default_public_rate_limit_per_min: int = 120
    default_apikey_rate_limit_per_min: int = 300

    # Pipeline scheduling
    enable_scheduler: bool = True
    weather_refresh_minutes: int = 30
    backup_interval_hours: int = 24

    # CORS (can be overridden via LANKAWEATHER_CORS_ORIGINS JSON list or LANKAWEATHER_CORS_ORIGINS_CSV comma-separated)
    cors_origins: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
    ]
    cors_origins_csv: str = ""

    @property
    def effective_cors_origins(self) -> list[str]:
        origins = list(self.cors_origins)
        if self.cors_origins_csv.strip():
            for item in self.cors_origins_csv.split(","):
                cleaned = item.strip().rstrip("/")
                if cleaned and cleaned not in origins:
                    origins.append(cleaned)
        return origins

    @property
    def raw_dir(self) -> Path:
        return self.data_root / "raw"

    @property
    def intermediate_dir(self) -> Path:
        return self.data_root / "intermediate"

    @property
    def processed_dir(self) -> Path:
        return self.data_root / "processed"

    @property
    def models_dir(self) -> Path:
        return self.processed_dir / "models"

    @property
    def static_dir(self) -> Path:
        return self.data_root / "static"

    @property
    def forecast_dir(self) -> Path:
        return self.data_root / "forecast"

    @property
    def analytics_dir(self) -> Path:
        return self.data_root / "analytics"

    @property
    def backups_dir(self) -> Path:
        return self.data_root / "backups"

    @property
    def sqlite_path(self) -> Path:
        return self.data_root / self.sqlite_db_name

    @property
    def sqlite_url(self) -> str:
        return f"sqlite:///{self.sqlite_path.as_posix()}"

    @property
    def duckdb_path(self) -> Path:
        return self.analytics_dir / self.duckdb_name

    @property
    def gpkg_path(self) -> Path:
        return self.static_dir / self.gpkg_name

    def resolve_storage_uri(self, uri: str) -> Path:
        """Resolve an abstract storage URI (e.g., local://processed/...) to a filesystem path."""
        if uri.startswith("local://"):
            rel = uri.removeprefix("local://").lstrip("/")
            return self.data_root / rel
        return Path(uri)

    def to_storage_uri(self, path: Path) -> str:
        """Convert a local path inside data_root to an object-storage-ready URI."""
        try:
            rel = path.resolve().relative_to(self.data_root.resolve())
            return f"local://{rel.as_posix()}"
        except ValueError:
            return path.as_posix()


settings = Settings()
