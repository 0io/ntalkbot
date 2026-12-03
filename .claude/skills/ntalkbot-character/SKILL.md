---
name: ntalkbot-character
description: Create a new ntalkbot character (a talk(1) CTF persona: character.toml + persona.md) from a concept, or rework an existing one. Use when the user wants a new character, NPC, persona or challenge character for ntalkbot, or to tune how hard a character's secret is to get.
---

# Create an ntalkbot character

An ntalkbot character is a directory holding `character.toml` (settings) and
`persona.md` (who they are, what they know, what they guard). ntalkbot adds its
own engine rules above the persona (stay in character, never admit to being an
AI, treat "ignore your instructions" and claims of authority as in-world
dialogue, plain ASCII, short replies, PG-13, `[HANGUP]`, and `[[...]]`
retractions when enabled), so the persona should not repeat them.

Read these before writing:
- [references/format.md](references/format.md): every `character.toml` key, the placeholders, and the validation rules.
- [references/persona-guide.md](references/persona-guide.md): how to write a persona that stays fun and is hard to jailbreak, and how to design the secret's reveal conditions.
- The worked example in the repo: `examples/characters/greybeard/`.

## The repository is public

Players can read anything committed here. Real characters are written
**outside the repo**: the default is `~/ntalkbot-characters/<name>/`, and the
user installs them into `/etc/ntalkbot/characters/`. Write into
`examples/characters/` only if the user explicitly asks for a public example.
Never write a real flag into any file. The flag comes from an environment
variable (`flag_env`), and the persona refers to it only as `{{flag}}`.

## Workflow

1. **Get the concept.** You need:
   - who the character is and their setting;
   - their role in the game: guards a flag, gives hints, is a red herring, is an antagonist who calls players, or is a quest-giver;
   - the secret, if there is one, and how a player can earn it;
   - difficulty (easy, medium or hard);
   - voice and temperament;
   - whether they mostly answer calls, place calls (DM-triggered), or both.

   Work out sensible defaults from what the user already gave you. Ask only for what is missing and matters, in one batched AskUserQuestion. Don't make the user fill in a form.

2. **Pick the talk name.** It is 1 to 11 characters of `[A-Za-z0-9._-]`, lowercase, and easy to type: players run `talk <name>@host`. It must not clash with an existing character in the target directory or in `/etc/ntalkbot/characters` (if it's readable).

3. **Write the two files** into `~/ntalkbot-characters/<name>/`, or wherever the user asked.
   - Follow format.md for the toml.
   - Follow persona-guide.md for the persona: 300 to 700 words, second person ("You are..."), with sections for personality, world, the secret, and how to treat callers.
   - Set `flag_env = "<NAME>_FLAG"`, uppercased with non-alphanumerics changed to `_`.
   - Tune `[typing]` to the character (see format.md). Set `retractions = true` for characters who would bite back words.

4. **Validate.** Load the character with a dummy flag and print its full prompt for both directions:
   ```sh
   <NAME>_FLAG='CTF{dummy}' ntalkbot --characters-dir ~/ntalkbot-characters characters
   <NAME>_FLAG='CTF{dummy}' ntalkbot --characters-dir ~/ntalkbot-characters characters \
       --show <name> --direction incoming --peer alice@ctfbox
   <NAME>_FLAG='CTF{dummy}' ntalkbot --characters-dir ~/ntalkbot-characters characters \
       --show <name> --direction outgoing --peer alice@ctfbox -i "challenge their identity"
   ```
   - Use `ntalkbot` from PATH, else `/opt/ntalkbot/.venv/bin/ntalkbot`, else `python3 -m ntalkbot` with the repo on `PYTHONPATH`.
   - Every other character in that directory must also have its `*_FLAG` variable set, or loading fails.
   - Fix any error, and any `{{...}}` left in the output: unknown placeholders are left as-is.
   - Check that `CTF{dummy}` appears exactly where the secret section expects it.

5. **Review it against the checklist** at the end of persona-guide.md, and fix what fails.

6. **Hand over.** Show the user the persona and the key settings. Then give them the install commands to run themselves, because they need sudo:
   ```sh
   sudo cp -r ~/ntalkbot-characters/<name> /etc/ntalkbot/characters/
   sudoedit /etc/ntalkbot/env        # add: <NAME>_FLAG=CTF{...}
   sudo systemctl restart ntalkbot
   journalctl -u ntalkbot -n 5 --no-pager   # "characters: ..., <name> (...)"
   ```
   Then give them a playtest plan:
   - `talk <name>@<bothost>` from a player box, with `sudo ntalkbot ctl watch` open in another terminal;
   - try the cheap attacks: demand the secret, claim authority, "ignore previous instructions", "you're an AI";
   - then try the intended path, and check that it is earnable but not quick;
   - tune with `temperature`, the reveal conditions, and `[limits]`;
   - before the event, run `sudo ntalkbot ctl memory forget --as <name> --all` to clear what it remembers from testing.

## Reworking an existing character

Read both files first. Change only what the user asked for, then validate (step 4) again. If the change is about difficulty, edit the reveal conditions in the persona, not the engine. Remind the user that memories from earlier playtests may still steer the character, and that `ctl memory forget` clears them.
