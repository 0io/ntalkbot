"""Command-line entrypoint for ntalkbot."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Optional


DEFAULT_CONFIG_PATH = Path("config.toml")


def _read_text_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ntalkbot command-line interface")

    system_prompt_group = parser.add_mutually_exclusive_group()
    system_prompt_group.add_argument(
        "--system-prompt",
        dest="system_prompt",
        help="System prompt string to seed the bot.",
    )
    system_prompt_group.add_argument(
        "--system-prompt-file",
        dest="system_prompt_file",
        type=Path,
        help="Path to a file containing the system prompt.",
    )

    parser.add_argument(
        "--initial-user-prompt",
        dest="initial_user_prompt",
        help="Initial user prompt to start the conversation.",
    )
    parser.add_argument(
        "--config",
        dest="config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to the config file (defaults to config.toml).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )

    return parser


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )


def resolve_system_prompt(
    system_prompt: Optional[str],
    system_prompt_file: Optional[Path],
) -> Optional[str]:
    if system_prompt_file is None:
        return system_prompt
    return _read_text_file(system_prompt_file).strip()


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    configure_logging(args.verbose)
    logger = logging.getLogger("ntalkbot")

    system_prompt = resolve_system_prompt(args.system_prompt, args.system_prompt_file)

    logger.debug("System prompt set: %s", bool(system_prompt))
    logger.debug("Initial user prompt provided: %s", bool(args.initial_user_prompt))
    logger.debug("Config path: %s", args.config)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
