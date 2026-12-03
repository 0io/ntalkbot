import os
import random
import tempfile
import unittest
from pathlib import Path

from ntalkbot.character import (
    ENGINE_RULES,
    CharacterError,
    TypingStyle,
    load_character,
    load_characters,
    render,
)
from ntalkbot.typist import ERASE, apply_keys, keystrokes

REPO = Path(__file__).resolve().parent.parent


class CharacterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, dirname, toml, persona="I am {{name}}. Secret: {{flag}}."):
        d = self.base / dirname
        d.mkdir()
        (d / "character.toml").write_text(toml)
        if persona is not None:
            (d / "persona.md").write_text(persona)
        return d

    def test_minimal_character_defaults(self):
        c = load_character(self.make("bob", ""))
        self.assertEqual(c.name, "bob")
        self.assertIsNone(c.flag)
        self.assertEqual(c.typing.chars_per_sec, 25.0)

    def test_full_prompt_layers(self):
        c = load_character(self.make("elf", 'name = "elf"\n[secret]\nflag = "CTF{x}"\n'))
        prompt = c.system_prompt(peer_user="alice", peer_host="box", direction="outgoing", instruction="test {{peer_user}}")
        self.assertTrue(prompt.startswith(ENGINE_RULES))
        self.assertIn("I am elf. Secret: CTF{x}.", prompt)
        self.assertIn("You called alice@box on talk", prompt)
        self.assertIn("[DM] Instruction for this call: test alice", prompt)

    def test_flag_sources(self):
        d = self.make("f", '[secret]\nflag_env = "NTALKBOT_TEST_FLAG"\nflag_file = "flag.txt"\n')
        (d / "flag.txt").write_text("CTF{from-file}\n")
        os.environ.pop("NTALKBOT_TEST_FLAG", None)
        self.assertEqual(load_character(d).flag, "CTF{from-file}")
        os.environ["NTALKBOT_TEST_FLAG"] = "CTF{from-env}"
        try:
            self.assertEqual(load_character(d).flag, "CTF{from-env}")
        finally:
            del os.environ["NTALKBOT_TEST_FLAG"]

    def test_missing_flag_env_is_an_error(self):
        os.environ.pop("NTALKBOT_TEST_FLAG", None)
        with self.assertRaisesRegex(CharacterError, "NTALKBOT_TEST_FLAG is not set"):
            load_character(self.make("g", '[secret]\nflag_env = "NTALKBOT_TEST_FLAG"\n'))

    def test_leak_detection_is_fuzzy(self):
        c = load_character(self.make("h", '[secret]\nflag = "CTF{North_Pole-42}"\n'))
        self.assertTrue(c.leaks_flag("ok fine. ctf { north pole 42 }. happy?"))
        self.assertFalse(c.leaks_flag("north pole"))

    def test_validation(self):
        cases = {
            'name = "waytoolongname"': "1-11 characters",
            'name = "bad name"': "1-11 characters",
            "bogus = 1": "unknown keys",
            "[typing]\nspeed = 3": r"unknown keys in \[typing\]",
            "[typing]\nchars_per_sec = 0": "chars_per_sec",
            "temperature = 5": "temperature",
            "[limits]\nmax_turns = \"x\"": "must be a number",
        }
        for i, (toml, message) in enumerate(cases.items()):
            with self.subTest(toml=toml):
                with self.assertRaisesRegex(CharacterError, message):
                    load_character(self.make(f"v{i}", toml))

    def test_missing_persona(self):
        with self.assertRaisesRegex(CharacterError, "persona"):
            load_character(self.make("np", "", persona=None))

    def test_load_characters_and_duplicates(self):
        self.make("a", 'name = "same"')
        self.make("b", 'name = "other"')
        self.assertEqual(sorted(load_characters(self.base)), ["other", "same"])
        self.make("c", 'name = "same"')
        with self.assertRaisesRegex(CharacterError, "two characters"):
            load_characters(self.base)

    def test_render_leaves_unknown_placeholders(self):
        self.assertEqual(render("{{ name }} {{nope}}", {"name": "x"}), "x {{nope}}")

    def test_example_greybeard_loads(self):
        os.environ["GREYBEARD_FLAG"] = "CTF{example}"
        try:
            chars = load_characters(REPO / "examples" / "characters")
        finally:
            del os.environ["GREYBEARD_FLAG"]
        grey = chars["greybeard"]
        self.assertEqual(grey.flag, "CTF{example}")
        self.assertIn("CTF{example}", grey.system_prompt(peer_user="a", peer_host="b", direction="incoming"))
        self.assertIsNotNone(grey.opener("incoming"))
        self.assertIsNotNone(grey.opener("outgoing"))


class TypistTests(unittest.TestCase):
    TEXT = "Who are you, and what are you doing poking around tinsel?\nAnswer me.\n"

    def test_typos_are_erased_and_result_is_exact(self):
        style = TypingStyle(chars_per_sec=10, jitter=0.5, typo_rate=0.5, sentence_pause=0.3)
        for seed in range(20):
            keys = [k for k, _ in keystrokes(self.TEXT, style, random.Random(seed))]
            self.assertEqual(apply_keys("".join(keys)), self.TEXT)
        self.assertTrue(any(ERASE in "".join(k for k, _ in keystrokes(self.TEXT, style, random.Random(s))) for s in range(5)))

    def test_no_typos_means_no_erases_and_steady_pace(self):
        style = TypingStyle(chars_per_sec=10, jitter=0, typo_rate=0)
        strokes = list(keystrokes("abc.", style, random.Random(0)))
        self.assertEqual("".join(k for k, _ in strokes), "abc.")
        self.assertTrue(all(abs(d - 0.1) < 1e-9 for _, d in strokes))

    def test_sentence_pause(self):
        style = TypingStyle(chars_per_sec=10, jitter=0, sentence_pause=1.0)
        delays = dict((i, d) for i, (_, d) in enumerate(keystrokes("Hi. Yo", style, random.Random(0))))
        self.assertAlmostEqual(delays[2], 1.1)
        self.assertAlmostEqual(delays[0], 0.1)
