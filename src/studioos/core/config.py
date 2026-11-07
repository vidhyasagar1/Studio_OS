"""Environment-driven configuration. Secrets are SecretStr and never printed or logged."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

from pydantic import BaseModel, Field, SecretStr

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def parse_env_file(path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE, '#' comments, optional quotes)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


class Settings(BaseModel):
    environment: str = "development"
    studio_name: str = Field(default="StudioOS Studio", min_length=1, max_length=80)
    db_path: Path = PROJECT_ROOT / "data" / "studioos.db"
    backup_dir: Path = PROJECT_ROOT / "data" / "backups"
    log_level: str = "INFO"
    log_dir: Path = PROJECT_ROOT / "logs"
    agents_dir: Path = PROJECT_ROOT / "agents"
    reports_dir: Path = PROJECT_ROOT / "data" / "reports"
    execution_timeout_seconds: float = Field(default=30.0, gt=0, le=3600)
    default_model: str = "unconfigured"
    external_api_enabled: bool = False          # must stay False until authorized
    anthropic_api_key: Optional[SecretStr] = None  # Anthropic API key (never a Claude Code token); used only by the gated client
    openai_api_key: Optional[SecretStr] = None     # OpenAI API key; used only by the gated client
    unity_project_path: Optional[Path] = None
    default_currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    session_ttl_minutes: int = Field(default=480, ge=5, le=1440)
    local_model_endpoint: Optional[str] = None             # loopback http(s) endpoint of an OpenAI-compatible local server
    spend_owner_threshold: float = Field(default=1000.0, gt=0)   # spend/budget approvals above this need an owner
    unity_editor_path: Optional[Path] = None               # fixed Unity.exe; unset = no Unity execution possible
    unity_execution_enabled: bool = False                  # must be switched on deliberately (default off)
    unity_run_timeout_seconds: float = Field(default=1800.0, gt=0, le=14400)
    # Filesystem allowlists: dashboard/CLI path inputs must resolve inside these roots.
    unity_roots: list[Path] = Field(default_factory=lambda: [PROJECT_ROOT / "unity"])
    import_roots: list[Path] = Field(default_factory=lambda: [PROJECT_ROOT / "memory", PROJECT_ROOT / "projects"])
    evidence_roots: list[Path] = Field(default_factory=lambda: [PROJECT_ROOT / "data" / "evidence"])

    def __repr__(self) -> str:
        return (f"Settings(env={self.environment}, db_path={self.db_path}, "
                f"log_level={self.log_level}, external_api_enabled={self.external_api_enabled}, "
                f"anthropic_key={'set' if self.anthropic_api_key else 'unset'}, openai_key={'set' if self.openai_api_key else 'unset'})")

    __str__ = __repr__

    def public_dict(self) -> dict:
        """Settings safe to display (no secrets)."""
        d = self.model_dump(exclude={"anthropic_api_key", "openai_api_key"})
        d["anthropic_api_key"] = "set" if self.anthropic_api_key else "unset"
        d["openai_api_key"] = "set" if self.openai_api_key else "unset"
        return {k: str(v) for k, v in d.items()}


def _path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _paths(value: str) -> list[Path]:
    return [_path(v) for v in value.split(os.pathsep) if v.strip()]


def _bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_settings(env: Optional[Mapping[str, str]] = None,
                  env_file: Optional[Path] = None) -> Settings:
    """Process env overrides .env file overrides defaults."""
    file_vals = parse_env_file(env_file if env_file is not None else PROJECT_ROOT / ".env")
    src = {**file_vals, **(os.environ if env is None else env)}
    kw: dict = {}
    for key, name, conv in [
        ("STUDIOOS_ENVIRONMENT", "environment", str),
        ("STUDIOOS_STUDIO_NAME", "studio_name", str),
        ("STUDIOOS_DB_PATH", "db_path", _path),
        ("STUDIOOS_BACKUP_DIR", "backup_dir", _path),
        ("STUDIOOS_LOG_LEVEL", "log_level", lambda v: v.upper()),
        ("STUDIOOS_LOG_DIR", "log_dir", _path),
        ("STUDIOOS_AGENTS_DIR", "agents_dir", _path),
        ("STUDIOOS_REPORTS_DIR", "reports_dir", _path),
        ("STUDIOOS_EXECUTION_TIMEOUT", "execution_timeout_seconds", float),
        ("STUDIOOS_DEFAULT_MODEL", "default_model", str),
        ("STUDIOOS_EXTERNAL_API_ENABLED", "external_api_enabled", _bool),
        ("STUDIOOS_ANTHROPIC_API_KEY", "anthropic_api_key", SecretStr),
        ("STUDIOOS_OPENAI_API_KEY", "openai_api_key", SecretStr),
        ("STUDIOOS_UNITY_PROJECT_PATH", "unity_project_path", _path),
        ("STUDIOOS_DEFAULT_CURRENCY", "default_currency", lambda v: v.strip().upper()),
        ("STUDIOOS_SESSION_TTL_MINUTES", "session_ttl_minutes", int),
        ("STUDIOOS_LOCAL_MODEL_ENDPOINT", "local_model_endpoint", str),
        ("STUDIOOS_SPEND_OWNER_THRESHOLD", "spend_owner_threshold", float),
        ("STUDIOOS_UNITY_EDITOR_PATH", "unity_editor_path", _path),
        ("STUDIOOS_UNITY_EXECUTION_ENABLED", "unity_execution_enabled", _bool),
        ("STUDIOOS_UNITY_RUN_TIMEOUT", "unity_run_timeout_seconds", float),
        ("STUDIOOS_UNITY_ROOTS", "unity_roots", _paths),
        ("STUDIOOS_IMPORT_ROOTS", "import_roots", _paths),
        ("STUDIOOS_EVIDENCE_ROOTS", "evidence_roots", _paths),
    ]:
        if (v := src.get(key)):
            kw[name] = conv(v)
    return Settings(**kw)
