"""Command-line entrypoint for ntalkbot."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Optional

from ntalkbot import __version__
from ntalkbot.bot import Bot
from ntalkbot.client import TalkError, parse_peer
from ntalkbot.config import Config, ConfigError, load_config
from ntalkbot.prompts import PromptError, load_initial_user_prompt, load_system_prompt

DEFAULT_CONFIG_PATH = Path("config.toml")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ntalkbot", description="An LLM chatbot you can talk(1) to."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        type=Path,
        help=f"TOML config file (default: ./{DEFAULT_CONFIG_PATH} if present)",
    )
    prompt = parser.add_mutually_exclusive_group()
    prompt.add_argument("--system-prompt", help="System prompt text.")
    prompt.add_argument("--system-prompt-file", type=Path, help="File containing the system prompt.")
    parser.add_argument(
        "--initial-user-prompt",
        help="Prompt sent to the LLM when a session opens, so the bot greets first.",
    )
    parser.add_argument("--model", help="LLM model name (overrides config).")
    parser.add_argument("--name", dest="bot_name", help="Login name the bot uses on the talk network.")
    parser.add_argument("--port", dest="talk_port", type=int, help="Talk daemon UDP port (default 518).")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging.")

    sub = parser.add_subparsers(dest="command", required=True)
    call_p = sub.add_parser("call", help="Call a user, like `talk user@host`.")
    call_p.add_argument("peer", help="user, user@host, host!user or host:user")
    call_p.add_argument("tty", nargs="?", default="", help="The peer's tty, if they are logged in more than once.")

    serve_p = sub.add_parser("serve", help="Run as the host's talk daemon and answer calls to the bot.")
    serve_p.add_argument("--bind", dest="serve_bind", help="Address to bind (default 0.0.0.0).")
    return parser


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _load(args: argparse.Namespace) -> tuple[Config, str, Optional[str]]:
    overrides = {
        "system_prompt_file": str(args.system_prompt_file) if args.system_prompt_file else None,
        "initial_user_prompt": args.initial_user_prompt,
        "model": args.model,
        "bot_name": args.bot_name,
        "talk_port": args.talk_port,
        "serve_bind": getattr(args, "serve_bind", None),
    }
    config_path = args.config if args.config is not None else DEFAULT_CONFIG_PATH
    config = load_config(config_path, overrides, required=args.config is not None)
    if not (config.openai_api_key or os.getenv("OPENAI_API_KEY")):
        hint = "set openai_api_key in the config or export OPENAI_API_KEY"
        if os.getenv("INVOCATION_ID"):  # running under systemd
            hint = (
                "the unit's EnvironmentFile (e.g. /etc/ntalkbot/env) must contain a line "
                "OPENAI_API_KEY=sk-... (no quotes needed, no 'export'), or set openai_api_key in the config"
            )
        raise ConfigError(f"No OpenAI API key: {hint}")
    system_prompt = load_system_prompt(
        system_prompt=args.system_prompt, system_prompt_path=config.system_prompt_file
    )
    greeting = load_initial_user_prompt(initial_prompt=config.initial_user_prompt)
    return config, system_prompt, greeting


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    logger = logging.getLogger("ntalkbot")

    try:
        config, system_prompt, greeting = _load(args)
    except (ConfigError, PromptError) as exc:
        logger.error("%s", exc)
        return 2

    bot = Bot(config=config, system_prompt=system_prompt, greeting_prompt=greeting)

    if args.command == "call":
        user, host = parse_peer(args.peer)
        try:
            bot.call(user, host, args.tty)
        except TalkError as exc:
            logger.error("%s", exc)
            return 1
        except KeyboardInterrupt:
            return 130
        return 0

    server = bot.make_daemon()
    try:
        addr = server.bind(config.serve_bind, config.talk_port)
    except PermissionError:
        logger.error(
            "cannot bind UDP port %d: needs root or CAP_NET_BIND_SERVICE (see contrib/ntalkbot.service)",
            config.talk_port,
        )
        return 1
    except OSError as exc:
        logger.error("cannot bind UDP %s:%d: %s (is in.ntalkd still enabled in inetd?)", config.serve_bind, config.talk_port, exc)
        return 1

    signal.signal(signal.SIGTERM, lambda *_: server.stop())
    logger.info("talk daemon listening on %s:%d; answering calls for %r", addr[0], addr[1], config.bot_name)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
