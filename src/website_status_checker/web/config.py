"""
Web GUI settings, read from environment variables (and an optional .env file).

Every field can be set with an environment variable of the same name in
upper case, e.g. ``MAX_URLS_PER_JOB=500``.
"""

import tempfile
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from website_status_checker import __version__

_DEFAULT_DATA_DIR = Path(tempfile.gettempdir()) / "website-status-checker"


class Settings(BaseSettings):
    """Settings for the web GUI."""

    # Environment
    env: str = Field(default="development", description="development, staging or production")
    debug: bool = Field(default=False, description="Enable debug mode")

    # Application
    app_name: str = Field(default="Website Status Checker")
    app_version: str = Field(default=__version__)

    # Server (used by wsc-web; the app always runs in one process because job state is in memory)
    host: str = Field(default="127.0.0.1", description="Bind address for wsc-web")
    port: int = Field(default=8000, description="Port for wsc-web")

    # CORS: the bundled UI is same-origin and needs none. Only set this to call the API from other sites.
    allowed_origins: str = Field(default="", description="Comma-separated CORS origins")

    # Uploads and results
    max_upload_size_mb: int = Field(default=100, ge=1)
    upload_dir: str = Field(default=str(_DEFAULT_DATA_DIR / "uploads"))
    export_dir: str = Field(default=str(_DEFAULT_DATA_DIR / "exports"))
    job_retention_hours: float = Field(default=24, gt=0, description="Delete jobs and their files after this")

    # Limits for each job (lower them for a public deployment)
    max_urls_per_job: int = Field(default=100_000, ge=1, description="Reject uploads with more rows")
    max_concurrency_per_job: int = Field(default=100, ge=1, description="Upper bound for the concurrency option")
    max_timeout_seconds: int = Field(default=60, ge=1, description="Upper bound for the timeout option")
    max_retries: int = Field(default=5, ge=0, description="Upper bound for the retry option")
    max_concurrent_jobs: int = Field(default=10, ge=1, description="Jobs that may run at the same time")

    # Rate limiting (per client IP)
    rate_limit_enabled: bool = Field(default=True)
    rate_limit_uploads_per_minute: int = Field(default=30, ge=1)
    rate_limit_jobs_per_hour: int = Field(default=60, ge=1)
    trusted_proxy_hops: int = Field(
        default=0, ge=0,
        description="Reverse proxies in front of the app. 0 uses the TCP peer address; "
                    "N uses the N-th address from the right of X-Forwarded-For.",
    )

    # TLS verification for checked sites
    ssl_verify_default: bool = Field(default=True)

    # Logging
    log_level: str = Field(default="INFO")
    log_format: str = Field(default="text")
    log_file: str = Field(default="")

    # Monitoring
    enable_metrics: bool = Field(default=True, description="Serve Prometheus metrics at /metrics")
    sentry_dsn: str = Field(default="", description="Send errors to Sentry (needs the sentry extra)")
    sentry_environment: str = Field(default="")

    # Security headers (Content-Security-Policy etc.)
    enable_security_headers: bool = Field(default=True)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore")

    @field_validator("upload_dir", "export_dir", mode="before")
    @classmethod
    def default_when_empty(cls, value, info):
        """An empty value (e.g. ``UPLOAD_DIR=`` copied from .env.example) means the default."""
        if value is None or not str(value).strip():
            return str(_DEFAULT_DATA_DIR / ("uploads" if info.field_name == "upload_dir" else "exports"))
        return value

    @field_validator("env")
    @classmethod
    def validate_env(cls, value):
        allowed = ["development", "staging", "production"]
        if value not in allowed:
            raise ValueError(f"env must be one of: {allowed}")
        return value

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value):
        allowed = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
        if value.upper() not in allowed:
            raise ValueError(f"log_level must be one of: {allowed}")
        return value.upper()

    @field_validator("log_format")
    @classmethod
    def validate_log_format(cls, value):
        if value not in ("text", "json"):
            raise ValueError("log_format must be 'text' or 'json'")
        return value

    @property
    def cors_origins(self) -> List[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_development(self) -> bool:
        return self.env == "development"

    @property
    def docs_enabled(self) -> bool:
        return not self.is_production

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    def get_cors_config(self) -> dict:
        return {
            "allow_origins": self.cors_origins,
            "allow_credentials": False,
            "allow_methods": ["GET", "POST"],
            "allow_headers": ["Content-Type"],
            "max_age": 600,
        }

    def validate_production_config(self) -> List[str]:
        """Warnings (and CRITICAL errors) for a production deployment."""
        issues: List[str] = []
        if not self.is_production:
            return issues
        if "*" in self.cors_origins:
            issues.append("CRITICAL: Wildcard '*' in allowed_origins is not allowed in production")
        localhost = [o for o in self.cors_origins if "localhost" in o]
        if localhost:
            issues.append(f"WARNING: Localhost origins in production: {localhost}")
        if self.debug:
            issues.append("WARNING: Debug mode is enabled in production")
        if not self.ssl_verify_default:
            issues.append("WARNING: SSL verification is disabled by default")
        if not self.rate_limit_enabled:
            issues.append("WARNING: Rate limiting is disabled")
        return issues


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the settings (read once per process)."""
    return Settings()
