from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import tomllib


@dataclass(frozen=True)
class Config:
    openai_api_key: str
    system_prompt_file: str
    typing_speed_chars_per_sec: float
    flush_interval_seconds: float
    initial_user_prompt: str | None = None


DEFAULTS: dict[str, Any] = {}
REQUIRED_KEYS = {
    "openai_api_key",
    "system_prompt_file",
    "typing_speed_chars_per_sec",
    "flush_interval_seconds",
}


class ConfigError(ValueError):
    pass


def load_config(config_path: str | Path, cli_overrides: Mapping[str, Any] | None = None) -> Config:
    config_file_path = Path(config_path)
    if not config_file_path.exists():
        raise ConfigError(f"Config file not found: {config_file_path}")

    with config_file_path.open("rb") as handle:
        data = tomllib.load(handle)

    if not isinstance(data, dict):
        raise ConfigError("Config file must contain a TOML table at the top level.")

    merged: dict[str, Any] = {**DEFAULTS, **data}
    if cli_overrides:
        merged.update({key: value for key, value in cli_overrides.items() if value is not None})

    missing = REQUIRED_KEYS - merged.keys()
    if missing:
        missing_list = ", ".join(sorted(missing))
        raise ConfigError(f"Missing required config values: {missing_list}")

    openai_api_key = _require_str(merged, "openai_api_key")
    system_prompt_file = _require_str(merged, "system_prompt_file")
    typing_speed_chars_per_sec = _require_number(merged, "typing_speed_chars_per_sec")
    flush_interval_seconds = _require_number(merged, "flush_interval_seconds")

    initial_user_prompt = None
    if "initial_user_prompt" in merged and merged["initial_user_prompt"] is not None:
        initial_user_prompt = _require_str(merged, "initial_user_prompt")

    return Config(
        openai_api_key=openai_api_key,
        system_prompt_file=system_prompt_file,
        typing_speed_chars_per_sec=typing_speed_chars_per_sec,
        flush_interval_seconds=flush_interval_seconds,
        initial_user_prompt=initial_user_prompt,
    )


def _require_str(values: Mapping[str, Any], key: str) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty string")
    return value


def _require_number(values: Mapping[str, Any], key: str) -> float:
    value = values.get(key)
    if not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number")
    if value <= 0:
        raise ConfigError(f"{key} must be greater than zero")
    return float(value)
