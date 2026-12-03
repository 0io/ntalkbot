"""Human-looking typing: uneven speed, pauses, and typos fixed with backspace.

talk(1) shows every keystroke, so a typo followed by DEL really appears on the
other person's screen and is then erased. DEL is the erase character we
announce in the talk handshake.
"""

from __future__ import annotations

import random
from typing import Iterator, Sequence

from ntalkbot.character import TypingStyle

ERASE = "\x7f"

# Neighbouring keys on a QWERTY keyboard, for plausible typos.
_NEIGHBOURS = {
    "a": "qwsz", "b": "vghn", "c": "xdfv", "d": "serfcx", "e": "wsdr", "f": "drtgvc",
    "g": "ftyhbv", "h": "gyujnb", "i": "ujko", "j": "huikmn", "k": "jiolm", "l": "kop",
    "m": "njk", "n": "bhjm", "o": "iklp", "p": "ol", "q": "wa", "r": "edft", "s": "awedxz",
    "t": "rfgy", "u": "yhji", "v": "cfgb", "w": "qase", "x": "zsdc", "y": "tghu", "z": "asx",
}


RETRACTION = "\x1e"  # placeholder in the text where a retraction is typed and erased


def keystrokes(
    text: str,
    style: TypingStyle,
    rng: random.Random,
    retractions: Sequence[str] = (),
    width: int = 72,
) -> Iterator[tuple[str, float]]:
    """Yield ``(key, delay_after)`` pairs that type ``text``.

    Each RETRACTION placeholder in ``text`` is replaced by the next string in
    ``retractions``: typed, hesitated over, and erased again. The keys, with
    each ERASE applied to the key before it, always spell exactly ``text``
    without the placeholders.
    """
    base = 1.0 / style.chars_per_sec
    pending = list(retractions)
    column = 0
    i = 0
    while i < len(text):
        char = text[i]
        if char == RETRACTION:
            words = pending.pop(0) if pending else ""
            # talk cannot erase back across a line break, so stay on this line.
            words = words[: max(0, width - column - 1)]
            if words:
                for key in words:
                    yield key, _delay(base, style.jitter, rng)
                yield "", base * rng.uniform(8, 16)  # the hesitation
                for _ in words:
                    yield ERASE, base * rng.uniform(0.6, 1.2)
                yield "", base * rng.uniform(2, 5)
            i += 1
            continue
        column = 0 if char == "\n" else column + 1
        word_start = char.isalpha() and (i == 0 or not text[i - 1].isalnum())
        if word_start and style.typo_rate and rng.random() < style.typo_rate:
            end = i
            while end < len(text) and text[end].isalpha():
                end += 1
            word = text[i:end]
            slip = rng.randrange(1, len(word)) if len(word) >= 3 else -1
            wrong = _neighbour(word[slip], rng) if slip > 0 else ""
            if slip > 0 and wrong != word[slip]:
                # Type up to the slip, hit a neighbouring key, maybe a couple
                # more letters, notice, erase back to the slip.
                overrun = min(rng.randint(0, 2), len(word) - slip - 1)
                typed = word[:slip] + wrong + word[slip + 1 : slip + 1 + overrun]
                for key in typed:
                    yield key, _delay(base, style.jitter, rng)
                yield "", base * rng.uniform(3, 8)  # the "hm, that's wrong" beat
                for _ in range(len(typed) - slip):
                    yield ERASE, base * rng.uniform(0.8, 1.5)
                for key in word[slip:]:
                    yield key, _delay(base, style.jitter, rng)
                column += len(word) - 1  # the first letter was counted above
                i = end
                continue
        pause = style.sentence_pause if char in ".!?" and (i + 1 == len(text) or text[i + 1] in " \n") else 0.0
        yield char, _delay(base, style.jitter, rng) + pause
        i += 1


def apply_keys(keys: str) -> str:
    """What the keystrokes look like on screen (for tests and transcripts)."""
    out: list[str] = []
    for key in keys:
        if key == ERASE:
            if out:
                out.pop()
        else:
            out.append(key)
    return "".join(out)


def _neighbour(char: str, rng: random.Random) -> str:
    options = _NEIGHBOURS.get(char.lower())
    if not options:
        return char
    wrong = rng.choice(options)
    return wrong.upper() if char.isupper() else wrong


def _delay(base: float, jitter: float, rng: random.Random) -> float:
    return max(0.0, base * (1 + rng.uniform(-jitter, jitter)))
