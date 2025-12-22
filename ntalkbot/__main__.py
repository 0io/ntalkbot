"""Command-line entrypoint for ntalkbot."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Optional

from ntalkbot.config import ConfigError, load_config
from ntalkbot.llm import OpenAIChatClient
from ntalkbot.ntalk import NTalkSession
from ntalkbot.prompts import PromptError, load_initial_user_prompt, load_system_prompt
from ntalkbot.runtime import RuntimeConfig, RuntimeLoop


DEFAULT_CONFIG_PATH = Path("config.toml")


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


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    configure_logging(args.verbose)
    logger = logging.getLogger("ntalkbot")

    try:
        config = load_config(
            args.config,
            cli_overrides={
                "system_prompt_file": str(args.system_prompt_file) if args.system_prompt_file else None,
                "initial_user_prompt": args.initial_user_prompt,
            },
        )
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    system_prompt_path: str | None
    if args.system_prompt_file is not None:
        system_prompt_path = str(args.system_prompt_file)
    elif args.system_prompt is None:
        system_prompt_path = config.system_prompt_file
    else:
        system_prompt_path = None
    try:
        system_prompt = load_system_prompt(
            system_prompt=args.system_prompt,
            system_prompt_path=system_prompt_path,
        )
        initial_user_prompt = load_initial_user_prompt(
            initial_prompt=args.initial_user_prompt,
            fallback_prompt=config.initial_user_prompt,
        )
    except PromptError as exc:
        logger.error("%s", exc)
        return 2

    logger.debug("System prompt set: %s", bool(system_prompt))
    logger.debug("Initial user prompt provided: %s", bool(initial_user_prompt))
    logger.debug("Config path: %s", args.config)

    chat_client = OpenAIChatClient(
        system_prompt=system_prompt,
        initial_user_prompt=initial_user_prompt,
        api_key=config.openai_api_key,
    )
    runtime_config = RuntimeConfig(
        flush_interval_seconds=config.flush_interval_seconds,
        typing_speed_chars_per_sec=config.typing_speed_chars_per_sec,
    )

    with NTalkSession() as session:
        runtime = RuntimeLoop(session, chat_client.send_message, runtime_config)
        runtime.run()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
