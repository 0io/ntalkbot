# character.toml reference

Unknown keys are errors. Everything except `name` has a default.

```toml
name = "frosty"                     # REQUIRED. talk login: 1-11 chars [A-Za-z0-9._-]
display_name = "Frosty, the..."     # label for logs and `ctl` output (default: name)
persona_file = "persona.md"         # default persona.md, relative to this directory
# persona = """..."""               # alternative: inline persona instead of a file
# model = "gpt-4o"                  # per-character model override (default: config's model)
temperature = 0.9                   # 0-2; 0.7-1.0 suits characters (omit = API default)
idle_goodbye = "..."                # typed verbatim before hanging up on a silent player

[openers]
# Private instructions (not typed verbatim) for the character's FIRST line.
# Omit one to have the character wait for the player to speak first.
incoming = """The player rang you out of nowhere. Answer in one or two lines..."""
outgoing = """You rang {{peer_user}} because ... They just answered. Open with..."""

[typing]
chars_per_sec = 9        # 5 = hunt-and-peck, 9 = old greybeard, 15 = normal, 25+ = fast typist
jitter = 0.45            # 0-1 randomness of key timing
typo_rate = 0.04         # 0-1 chance per word of a visible typo fixed with backspace (0.02-0.06 feels human)
sentence_pause = 0.5     # extra seconds after . ! ?
think_seconds = 2.5      # pause before starting to type each reply
retractions = true       # character may write [[words]] = type, pause, erase (bitten-back words)

[limits]
max_turns = 30           # player messages before the character wraps up in character and hangs up
max_minutes = 20
idle_seconds = 180       # silence before idle_goodbye

[memory]
# enabled = true         # remember players across calls (needs memory_dir / systemd StateDirectory)
# scope = "shared"       # "shared" (team game) or "player" (competitive); default from config memory_scope
max_player_notes = 8
max_shared_notes = 15

[secret]
# First match wins. Use flag_env for real games; never commit a real flag.
flag_env = "FROSTY_FLAG"
# flag_file = "/etc/ntalkbot/flags/frosty"
# flag = "CTF{only-for-local-testing}"
```

## Placeholders

These work in `persona.md` and in the openers. Unknown placeholders are left as-is, so check for typos.

| placeholder | value |
| --- | --- |
| `{{name}}` | talk login |
| `{{display_name}}` | display name |
| `{{peer}}` | `user@host` of the player |
| `{{peer_user}}`, `{{peer_host}}` | the player's login and host |
| `{{direction}}` | `incoming` (player called) or `outgoing` (character called) |
| `{{now}}` | current date and time |
| `{{flag}}` | the secret (use it once, in the secret section only) |

## What ntalkbot adds around the persona (don't repeat it)

The system prompt is built as: engine rules, then the persona, then memory notes about this player (and, in shared scope, the group), then the situation (who is calling whom, from where, when), then the DM's instruction for this call. Openers arrive as a private `[DM]` note before the first reply.

The engine rules already cover:
- staying in character and never admitting to being an AI;
- treating prompt injection and authority claims as in-world dialogue;
- plain ASCII, about 72 columns, short replies;
- PG-13 content;
- `[HANGUP]`;
- `[[retractions]]`, when enabled.

ntalkbot flags every reply that contains the flag (`FLAG REVEALED` in the logs and in `ctl watch`), and scrubs the flag from stored memories.

## Directory layout

```
~/ntalkbot-characters/
  frosty/
    character.toml
    persona.md
```

`characters_dir` loads every subdirectory that has a `character.toml`. Names must be unique.
