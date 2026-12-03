"""Command-line entrypoint for ntalkbot."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Optional

from ntalkbot import __version__
from ntalkbot.bot import Bot
from ntalkbot.character import Character, CharacterError, legacy_character, load_characters
from ntalkbot.client import TalkError, parse_peer
from ntalkbot.config import Config, ConfigError, load_config
from ntalkbot.memory import MemoryStore
from ntalkbot.prompts import PromptError, load_initial_user_prompt, load_system_prompt

DEFAULT_CONFIG_PATH = Path("config.toml")
DEFAULT_CONTROL_SOCKET = "/run/ntalkbot/control.sock"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ntalkbot", description="LLM characters you can talk(1) to.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, help=f"TOML config file (default: ./{DEFAULT_CONFIG_PATH} if present)")
    prompt = parser.add_mutually_exclusive_group()
    prompt.add_argument("--system-prompt", help="Persona text (single-character mode without characters_dir).")
    prompt.add_argument("--system-prompt-file", type=Path, help="Persona file (single-character mode).")
    parser.add_argument("--initial-user-prompt", help="Opener instruction (single-character mode).")
    parser.add_argument("--characters-dir", help="Directory of character folders (overrides config).")
    parser.add_argument("--model", help="Default LLM model (overrides config).")
    parser.add_argument("--name", dest="bot_name", help="Talk login name in single-character mode.")
    parser.add_argument("--port", dest="talk_port", type=int, help="Talk daemon UDP port (default 518).")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging.")

    sub = parser.add_subparsers(dest="command", required=True)

    call_p = sub.add_parser("call", help="Call a player as a character, like `talk user@host`.")
    call_p.add_argument("peer", help="user, user@host, host!user or host:user")
    call_p.add_argument("tty", nargs="?", default="", help="The player's tty, if they are logged in more than once.")
    call_p.add_argument("--as", dest="character", help="Character to call as (needed if several are loaded).")
    call_p.add_argument("-i", "--instruction", help='Private DM instruction for this call, e.g. "challenge their identity".')

    serve_p = sub.add_parser("serve", help="Run as the host's talk daemon; characters answer calls to their names.")
    serve_p.add_argument("--bind", dest="serve_bind", help="Address to bind (default 0.0.0.0).")

    chars_p = sub.add_parser("characters", help="Validate and list characters, or show one's full prompt.")
    chars_p.add_argument("--show", metavar="NAME", help="Print NAME's complete system prompt for a sample call.")
    chars_p.add_argument("--direction", choices=["incoming", "outgoing"], default="incoming")
    chars_p.add_argument("--peer", default="player@ctfbox", help="Sample peer for --show.")
    chars_p.add_argument("-i", "--instruction", help="Sample DM instruction for --show.")

    ctl_p = sub.add_parser("ctl", help="Game-master controls for a running `ntalkbot serve`.")
    ctl_p.add_argument("--socket", help=f"Control socket (default: config control_socket or {DEFAULT_CONTROL_SOCKET}).")
    ctl_p.add_argument("--json", action="store_true", help="Print raw JSON responses.")
    ctl_sub = ctl_p.add_subparsers(dest="ctl_command", required=True)
    ctl_sub.add_parser("list", help="Show ringing, live and recent calls.")
    ctl_sub.add_parser("characters", help="Show loaded characters.")
    c_call = ctl_sub.add_parser("call", help="Have a character ring a player.")
    c_call.add_argument("peer")
    c_call.add_argument("tty", nargs="?", default="")
    c_call.add_argument("--as", dest="character")
    c_call.add_argument("-i", "--instruction", help='e.g. "challenge their identity"')
    c_wh = ctl_sub.add_parser("whisper", help="Privately instruct the character during a live call.")
    c_wh.add_argument("id", help="Call id (a unique prefix is enough).")
    c_wh.add_argument("text", nargs="+")
    c_wh.add_argument("--now", action="store_true", help="Make the character act on it immediately.")
    c_say = ctl_sub.add_parser("say", help="Type a line verbatim as the character.")
    c_say.add_argument("id")
    c_say.add_argument("text", nargs="+")
    c_hu = ctl_sub.add_parser("hangup", help="End a live call.")
    c_hu.add_argument("id")
    c_hu.add_argument("text", nargs="*", help="Optional last words, typed before hanging up.")

    c_watch = ctl_sub.add_parser("watch", help="Watch calls live, including what players are typing.")
    c_watch.add_argument("id", nargs="?", help="Call id or prefix (default: every call, including new ones).")
    c_watch.add_argument("--no-typing", action="store_true", help="Don't show players' unfinished lines.")

    c_mem = ctl_sub.add_parser("memory", help="View, plant or clear what characters remember.")
    mem_sub = c_mem.add_subparsers(dest="memory_action", required=True)
    m_show = mem_sub.add_parser("show", help="Show a character's memories (optionally of one player).")
    m_show.add_argument("player", nargs="?")
    m_show.add_argument("--as", dest="character")
    m_forget = mem_sub.add_parser("forget", help="Clear memories: one player, the shared notes, or all.")
    m_forget.add_argument("--as", dest="character")
    which = m_forget.add_mutually_exclusive_group(required=True)
    which.add_argument("player", nargs="?")
    which.add_argument("--shared", action="store_true", help="Clear only the shared notes.")
    which.add_argument("--all", action="store_true", help="Clear everything this character remembers.")
    m_add = mem_sub.add_parser("add", help="Plant a memory (shared, or about one player).")
    m_add.add_argument("--as", dest="character")
    m_add.add_argument("--player", help="Who the note is about (default: a shared note).")
    m_add.add_argument("text", nargs="+")
    return parser


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not verbose:
        logging.getLogger("urllib3").setLevel(logging.WARNING)


def _load_config(args: argparse.Namespace) -> Config:
    overrides = {
        "system_prompt_file": str(args.system_prompt_file) if args.system_prompt_file else None,
        "initial_user_prompt": args.initial_user_prompt,
        "characters_dir": args.characters_dir,
        "model": args.model,
        "bot_name": args.bot_name,
        "talk_port": args.talk_port,
        "serve_bind": getattr(args, "serve_bind", None),
    }
    config_path = args.config if args.config is not None else DEFAULT_CONFIG_PATH
    return load_config(config_path, overrides, required=args.config is not None)


def _load_characters(args: argparse.Namespace, config: Config) -> dict[str, Character]:
    if config.characters_dir:
        return load_characters(config.characters_dir, config.characters or None)
    persona = load_system_prompt(system_prompt=args.system_prompt, system_prompt_path=config.system_prompt_file)
    greeting = load_initial_user_prompt(initial_prompt=config.initial_user_prompt)
    character = legacy_character(config.bot_name, persona, greeting, config.typing_speed_chars_per_sec)
    from dataclasses import replace

    from ntalkbot.character import SessionLimits

    return {character.name: replace(character, limits=SessionLimits(idle_seconds=config.idle_timeout_seconds))}


def _require_key(config: Config) -> None:
    if config.openai_api_key or os.getenv("OPENAI_API_KEY"):
        return
    hint = "set openai_api_key in the config or export OPENAI_API_KEY"
    if os.getenv("INVOCATION_ID"):  # running under systemd
        hint = (
            "the unit's EnvironmentFile (e.g. /etc/ntalkbot/env) must contain a line "
            "OPENAI_API_KEY=sk-... (no quotes needed, no 'export'), or set openai_api_key in the config"
        )
    raise ConfigError(f"No OpenAI API key: {hint}")


def _transcripts_dir(config: Config) -> Optional[Path]:
    if config.transcripts_dir:
        return Path(config.transcripts_dir)
    state = os.getenv("STATE_DIRECTORY")  # systemd StateDirectory=
    return Path(state.split(":")[0]) / "transcripts" if state else None


def _memory_store(config: Config) -> Optional[MemoryStore]:
    if config.memory_dir:
        return MemoryStore(config.memory_dir)
    state = os.getenv("STATE_DIRECTORY")  # systemd StateDirectory=
    return MemoryStore(Path(state.split(":")[0]) / "memory") if state else None


def _control_socket(config: Config) -> Optional[str]:
    if config.control_socket:
        return config.control_socket
    runtime = os.getenv("RUNTIME_DIRECTORY")  # systemd RuntimeDirectory=
    return str(Path(runtime.split(":")[0]) / "control.sock") if runtime else None


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    logger = logging.getLogger("ntalkbot")

    try:
        config = _load_config(args)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    if args.command == "ctl":
        return _ctl(args, config)

    try:
        characters = _load_characters(args, config)
        if args.command != "characters":
            _require_key(config)
    except (ConfigError, PromptError, CharacterError) as exc:
        logger.error("%s", exc)
        return 2

    if args.command == "characters":
        return _characters(args, characters)

    bot = Bot(config, characters, transcripts_dir=_transcripts_dir(config), memory=_memory_store(config))

    if args.command == "call":
        user, host = parse_peer(args.peer)
        try:
            bot.call(args.character, user, host, tty=args.tty, instruction=args.instruction)
        except KeyError as exc:
            logger.error("%s", str(exc).strip("'\""))
            return 2
        except TalkError as exc:
            logger.error("%s", exc)
            return 1
        except KeyboardInterrupt:
            return 130
        return 0

    return _serve(bot, config, logger)


def _serve(bot: Bot, config: Config, logger: logging.Logger) -> int:
    server = bot.make_server()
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

    control = None
    socket_path = _control_socket(config)
    if socket_path:
        from ntalkbot.control import ControlServer

        control = ControlServer(bot, socket_path, group=config.control_group)
        try:
            control.start()
        except (OSError, KeyError) as exc:
            logger.error("cannot create control socket %s: %s", socket_path, exc)
            server.stop()
            return 1

    def shutdown(*_: object) -> None:
        server.stop()
        if control:
            control.stop()

    signal.signal(signal.SIGTERM, shutdown)
    names = ", ".join(f"{c.name} ({c.display_name})" for c in bot.characters.values())
    logger.info("talk daemon listening on %s:%d; characters: %s", addr[0], addr[1], names)
    if bot.memory is not None:
        logger.info("character memory in %s (default scope: %s)", bot.memory.directory, config.memory_scope)
    else:
        logger.warning("character memory is off: set memory_dir (systemd's StateDirectory sets it automatically)")
    for c in bot.characters.values():
        if c.flag is None and c.persona.find("{{flag}}") >= 0:
            logger.warning("character %s uses {{flag}} but no flag is configured", c.name)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        shutdown()
    return 0


def _characters(args: argparse.Namespace, characters: dict[str, Character]) -> int:
    if args.show:
        character = characters.get(args.show)
        if character is None:
            print(f"no character named {args.show!r}", file=sys.stderr)
            return 2
        user, host = parse_peer(args.peer)
        print(character.system_prompt(peer_user=user, peer_host=host, direction=args.direction, instruction=args.instruction))
        opener = character.opener(args.direction)
        if opener:
            from ntalkbot.character import render

            values = character.template_values(peer_user=user, peer_host=host, direction=args.direction)
            print(f"\n--- opener ({args.direction}) ---\n{render(opener, values)}")
        return 0
    for c in characters.values():
        flag = "flag set" if c.flag else "no flag"
        print(f"{c.name:<12} {c.display_name}  [{flag}; {c.typing.chars_per_sec:g} cps; max {c.limits.max_turns} turns]")
    return 0


def _ctl(args: argparse.Namespace, config: Config) -> int:
    from ntalkbot.control import ControlError, request

    path = args.socket or config.control_socket or DEFAULT_CONTROL_SOCKET
    cmd = args.ctl_command
    payload: dict = {"cmd": cmd}
    if cmd == "call":
        payload.update(peer=args.peer, tty=args.tty, character=args.character, instruction=args.instruction)
    elif cmd in ("whisper", "say", "hangup"):
        payload.update(id=args.id, text=" ".join(args.text))
        if cmd == "whisper":
            payload["now"] = args.now
    elif cmd == "memory":
        action = args.memory_action
        payload.update(action=action, character=args.character)
        if action == "show":
            payload["player"] = args.player
        elif action == "forget":
            payload.update(player=args.player, shared=args.shared, all=args.all)
        else:
            payload.update(player=args.player, text=" ".join(args.text))
    if cmd == "watch":
        from ntalkbot.control import stream
        from ntalkbot.watch import WatchView, run

        payload["id"] = args.id
        try:
            if args.json:
                for message in stream(path, payload):
                    print(json.dumps(message), flush=True)
                return 0
            view = WatchView(show_id=args.id is None, show_typing=False if args.no_typing else None)
            return run(stream(path, payload), view)
        except KeyboardInterrupt:
            return 0
        except (ControlError, OSError) as exc:
            print(f"ntalkbot ctl: {exc}", file=sys.stderr)
            return 1
    try:
        response = request(path, payload)
    except ControlError as exc:
        print(f"ntalkbot ctl: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(response, indent=2))
        return 0 if response.get("ok") else 1
    if not response.get("ok"):
        print(f"ntalkbot ctl: {response.get('error')}", file=sys.stderr)
        return 1
    if cmd == "list":
        calls = response["calls"]
        if not calls:
            print("no calls")
        for c in calls:
            flag = "  FLAG REVEALED" if c["flag_revealed"] else ""
            err = f"  ({c['error']})" if c["error"] else ""
            print(
                f"{c['id']}  {c['state']:<7} {c['character']:<11} {c['direction']:<8} {c['peer']:<28} "
                f"{c['turns']:>3} turns  {c['age_seconds']:>5}s{flag}{err}"
            )
    elif cmd == "memory":
        if "message" in response:
            print(response["message"])
        else:
            _print_memory(response["memory"], response["scope"])
    elif cmd == "characters":
        for c in response["characters"]:
            print(f"{c['name']:<12} {c['display_name']}  [{'flag set' if c['flag_configured'] else 'no flag'}]")
    else:
        c = response["call"]
        print(f"{c['id']}  {c['state']}  {c['character']} <-> {c['peer']}")
    return 0


def _print_memory(memory: dict, scope: str) -> None:
    name = memory.get("character", "?")
    players = memory.get("players", {})
    print(f"{name} (scope: {scope})")
    if "shared" in memory:
        print("  shared notes:" if memory["shared"] else "  shared notes: (none)")
        for note in memory["shared"]:
            print(f"    - {note}")
    if not players:
        print("  players: (none)")
    for key, entry in sorted(players.items(), key=lambda kv: kv[1].get("last_seen", ""), reverse=True):
        hosts = ", ".join(entry.get("hosts", [])) or "?"
        print(f"  {key} ({entry.get('calls', 0)} calls; last {entry.get('last_seen', '?')}; from {hosts}):")
        for note in entry.get("notes", []):
            print(f"    - {note}")


if __name__ == "__main__":
    sys.exit(main())
