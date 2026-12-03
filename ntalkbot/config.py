"""TOML configuration for ntalkbot."""

from __future__ import annotations

import ipaddress
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping, Optional

DEFAULT_ALLOW_FROM = (
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",  # CGNAT / Tailscale
)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    # LLM
    openai_api_key: Optional[str] = None
    model: str = "gpt-4o-mini"
    base_url: str = "https://api.openai.com/v1"
    system_prompt_file: Optional[str] = None
    initial_user_prompt: Optional[str] = None
    max_history_messages: int = 40
    # Conversation pacing
    typing_speed_chars_per_sec: float = 25.0
    flush_interval_seconds: float = 1.5
    partial_line_timeout_seconds: float = 6.0
    line_width: int = 72
    idle_timeout_seconds: float = 600.0
    # Talk protocol
    bot_name: str = "ntalkbot"
    talk_port: int = 518
    local_daemon_host: str = "127.0.0.1"
    call_timeout_seconds: float = 120.0
    # serve mode
    serve_bind: str = "0.0.0.0"
    allow_from: tuple[str, ...] = field(default=DEFAULT_ALLOW_FROM)
    max_sessions: int = 4
    player_cooldown_seconds: float = 20.0
    # Characters (when unset, a single character is built from bot_name,
    # system_prompt_file and initial_user_prompt)
    characters_dir: Optional[str] = None
    characters: tuple[str, ...] = ()
    transcripts_dir: Optional[str] = None
    # Long-term character memory (kept until cleared with `ntalkbot ctl memory forget`)
    memory_dir: Optional[str] = None
    memory_scope: str = "shared"  # "shared" (cooperative) or "player" (competitive)
    # Game-master control socket for `ntalkbot ctl` (serve mode only)
    control_socket: Optional[str] = None
    control_group: Optional[str] = None


_OPTIONAL_STR = {
    "openai_api_key",
    "system_prompt_file",
    "initial_user_prompt",
    "characters_dir",
    "transcripts_dir",
    "memory_dir",
    "control_socket",
    "control_group",
}
_PATH_KEYS = {"system_prompt_file", "characters_dir", "transcripts_dir", "memory_dir", "control_socket"}
_STR = {"model", "base_url", "bot_name", "local_daemon_host", "serve_bind"}
_POSITIVE_FLOAT = {
    "typing_speed_chars_per_sec",
    "flush_interval_seconds",
    "partial_line_timeout_seconds",
    "idle_timeout_seconds",
    "call_timeout_seconds",
}
_NON_NEGATIVE_FLOAT = {"player_cooldown_seconds"}
_POSITIVE_INT = {"max_history_messages", "line_width", "talk_port", "max_sessions"}
KNOWN_KEYS = {f.name for f in fields(Config)}


def load_config(
    config_path: str | Path | None,
    cli_overrides: Mapping[str, Any] | None = None,
    *,
    required: bool = False,
) -> Config:
    """Load ``config_path`` (if it exists) and apply non-None CLI overrides.

    A missing file is an error only when ``required`` is set, i.e. the user
    named it explicitly.
    """
    data: dict[str, Any] = {}
    if config_path is not None:
        path = Path(config_path)
        if path.exists():
            try:
                with path.open("rb") as handle:
                    data = tomllib.load(handle)
            except tomllib.TOMLDecodeError as exc:
                raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
            base_dir = path.parent
        elif required:
            raise ConfigError(f"Config file not found: {path}")
        else:
            base_dir = Path.cwd()
    else:
        base_dir = Path.cwd()

    unknown = set(data) - KNOWN_KEYS
    if unknown:
        raise ConfigError(f"Unknown config keys: {', '.join(sorted(unknown))}")

    # Relative paths in the file are relative to the file itself.
    for key in _PATH_KEYS:
        if isinstance(data.get(key), str):
            data[key] = str(base_dir / os.path.expanduser(data[key]))

    if cli_overrides:
        data.update({k: v for k, v in cli_overrides.items() if v is not None})

    values: dict[str, Any] = {}
    for key, value in data.items():
        if key in _OPTIONAL_STR:
            values[key] = _require_str(key, value)
        elif key in _STR:
            values[key] = _require_str(key, value)
        elif key in _POSITIVE_FLOAT:
            values[key] = _require_positive(key, value, float)
        elif key in _POSITIVE_INT:
            values[key] = _require_positive(key, value, int)
        elif key in _NON_NEGATIVE_FLOAT:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ConfigError(f"{key} must be a number >= 0")
            values[key] = float(value)
        elif key == "allow_from":
            values[key] = _require_networks(value)
        elif key == "memory_scope":
            if value not in ("shared", "player"):
                raise ConfigError('memory_scope must be "shared" or "player"')
            values[key] = value
        elif key == "characters":
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                raise ConfigError("characters must be a list of character directory names")
            values[key] = tuple(value)

    if "bot_name" in values and len(values["bot_name"]) > 11:
        raise ConfigError("bot_name must be at most 11 characters (talk protocol limit)")
    if "talk_port" in values and values["talk_port"] > 65535:
        raise ConfigError("talk_port must be a valid port number")
    return Config(**values)


def _require_str(key: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty string")
    return value


def _require_positive(key: str, value: Any, kind: type) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number")
    if kind is int and not float(value).is_integer():
        raise ConfigError(f"{key} must be a whole number")
    if value <= 0:
        raise ConfigError(f"{key} must be greater than zero")
    return kind(value)


def _require_networks(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError("allow_from must be a list of CIDR strings")
    for net in value:
        try:
            ipaddress.ip_network(net, strict=False)
        except ValueError as exc:
            raise ConfigError(f"allow_from: invalid network {net!r}") from exc
    return tuple(value)
