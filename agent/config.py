"""Load config.yaml and .env into typed settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EFFORT_LEVELS = {"low", "medium", "high", "xhigh", "max"}


class ConfigError(ValueError):
    """Raised when config.yaml is missing or invalid."""


@dataclass(frozen=True)
class Price:
    """USD per 1M tokens for one model."""

    input: float
    output: float
    cache_read: float
    cache_write: float


@dataclass(frozen=True)
class Config:
    """All runtime settings. Paths are absolute."""

    model: str
    backend: str = "subscription"
    effort: str = "medium"
    timezone: str = "America/Chicago"
    max_steps: int = 15
    max_tokens: int = 16000
    fallbacks: bool = True
    materials_path: Path = PROJECT_ROOT / "materials"
    db_path: Path = PROJECT_ROOT / "cram.db"
    prompts_dir: Path = PROJECT_ROOT / "prompts"
    course_aliases: dict[str, str] = field(default_factory=dict)
    pricing: dict[str, Price] = field(default_factory=dict)
    study_hours: dict[str, float] = field(default_factory=lambda: {"weekday": 3.0, "weekend": 4.0})
    plans_path: Path = PROJECT_ROOT / "plans"


def _resolve(root: Path, value: Any, default: str) -> Path:
    """Resolve a config path relative to the project root."""
    p = Path(value or default).expanduser()
    return p if p.is_absolute() else root / p


@cache
def get_config() -> Config:
    """Process-wide config for tools (loaded once)."""
    return load_config()


LOCAL_CONFIG = "config.local.yaml"


def load_config(path: Path | None = None) -> Config:
    """Read config.yaml, then config.local.yaml next to it (personal, gitignored) on top.

    Keys in the local file replace the same keys in config.yaml. Also loads .env.
    """
    path = Path(path or os.environ.get("CRAM_CONFIG") or PROJECT_ROOT / "config.yaml")
    root = path.parent
    load_dotenv(root / ".env")
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    raw: dict[str, Any] = yaml.safe_load(path.read_text()) or {}
    local = root / LOCAL_CONFIG
    if local.exists():
        overrides = yaml.safe_load(local.read_text()) or {}
        if not isinstance(overrides, dict):
            raise ConfigError(f"{LOCAL_CONFIG} must be a mapping of settings")
        raw.update(overrides)

    model = raw.get("model")
    if not model or not isinstance(model, str):
        raise ConfigError("config.yaml: 'model' is required")
    effort = raw.get("effort", "medium")
    if effort not in EFFORT_LEVELS:
        raise ConfigError(f"config.yaml: 'effort' must be one of {sorted(EFFORT_LEVELS)}")
    max_steps = int(raw.get("max_steps", 15))
    if max_steps < 1:
        raise ConfigError("config.yaml: 'max_steps' must be >= 1")

    try:
        pricing = {name: Price(**p) for name, p in (raw.get("pricing") or {}).items()}
    except TypeError as e:
        raise ConfigError(f"config.yaml: bad pricing entry ({e})") from e

    backend = raw.get("backend", "subscription")
    if backend not in ("subscription", "api"):
        raise ConfigError("config.yaml: 'backend' must be 'subscription' or 'api'")

    return Config(
        model=model,
        backend=backend,
        effort=effort,
        timezone=str(raw.get("timezone", "America/Chicago")),
        max_steps=max_steps,
        max_tokens=int(raw.get("max_tokens", 16000)),
        fallbacks=bool(raw.get("fallbacks", True)),
        materials_path=_resolve(root, raw.get("materials_path"), "materials"),
        db_path=_resolve(root, raw.get("db_path"), "cram.db"),
        prompts_dir=_resolve(root, raw.get("prompts_dir"), "prompts"),
        course_aliases=dict(raw.get("course_aliases") or {}),
        pricing=pricing,
        study_hours=_study_hours(raw.get("study_hours")),
        plans_path=_resolve(root, raw.get("plans_path"), "plans"),
    )


def _study_hours(value: Any) -> dict[str, float]:
    """Default hours per day for /plan: {weekday, weekend} plus optional day names (mon, sat, ...)."""
    hours = {"weekday": 3.0, "weekend": 4.0}
    if value is None:
        return hours
    if not isinstance(value, dict):
        raise ConfigError("config.yaml: 'study_hours' must be a mapping like {weekday: 3, weekend: 4}")
    for k, v in value.items():
        key = str(k).lower()
        key = key if key in hours else key[:3]  # "saturday" -> "sat"
        try:
            hours[key] = float(v)
        except (TypeError, ValueError):
            raise ConfigError(f"config.yaml: study_hours.{k} must be a number") from None
    return hours
