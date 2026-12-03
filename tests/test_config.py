import tempfile
import unittest
from pathlib import Path

from ntalkbot.config import DEFAULT_ALLOW_FROM, ConfigError, load_config
from ntalkbot.prompts import (
    DEFAULT_SYSTEM_PROMPT,
    PromptError,
    load_initial_user_prompt,
    load_system_prompt,
)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        path = self.dir / "config.toml"
        path.write_text(text)
        return path

    def test_defaults_when_file_missing_and_optional(self):
        cfg = load_config(self.dir / "nope.toml")
        self.assertEqual(cfg.talk_port, 518)
        self.assertEqual(cfg.allow_from, DEFAULT_ALLOW_FROM)

    def test_missing_required_file(self):
        with self.assertRaisesRegex(ConfigError, "not found"):
            load_config(self.dir / "nope.toml", required=True)

    def test_values_overrides_and_relative_prompt_path(self):
        path = self.write(
            'model = "m"\nsystem_prompt_file = "prompts/sys.txt"\ntyping_speed_chars_per_sec = 40\n'
            'allow_from = ["10.0.0.0/8"]\nmax_sessions = 2\n'
        )
        cfg = load_config(path, {"model": "override", "bot_name": None})
        self.assertEqual(cfg.model, "override")
        self.assertEqual(cfg.system_prompt_file, str(self.dir / "prompts/sys.txt"))
        self.assertEqual(cfg.typing_speed_chars_per_sec, 40.0)
        self.assertEqual(cfg.allow_from, ("10.0.0.0/8",))
        self.assertEqual(cfg.max_sessions, 2)

    def test_validation_errors(self):
        cases = {
            'typing_speed_chars_per_sec = "25"': "must be a number",
            "flush_interval_seconds = 0": "greater than zero",
            "max_sessions = 1.5": "whole number",
            "max_sessions = true": "must be a number",
            'bot_name = "waytoolongname"': "at most 11",
            'allow_from = ["not-a-net"]': "invalid network",
            'model = ""': "non-empty",
            "bogus = 1": "Unknown config keys",
            "talk_port = 70000": "valid port",
            "this is = = not toml": "Invalid TOML",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                with self.assertRaisesRegex(ConfigError, message):
                    load_config(self.write(text))


class PromptTests(unittest.TestCase):
    def test_string_beats_file_and_default(self):
        self.assertEqual(load_system_prompt(system_prompt=" hi ", system_prompt_path="/nonexistent"), "hi")
        self.assertEqual(load_system_prompt(), DEFAULT_SYSTEM_PROMPT)

    def test_file_errors(self):
        with self.assertRaisesRegex(PromptError, "Cannot read"):
            load_system_prompt(system_prompt_path="/nonexistent/prompt.txt")
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as handle:
            handle.write("   \n")
            handle.flush()
            with self.assertRaisesRegex(PromptError, "cannot be empty"):
                load_system_prompt(system_prompt_path=handle.name)

    def test_initial_prompt_optional(self):
        self.assertIsNone(load_initial_user_prompt())
        self.assertEqual(load_initial_user_prompt(initial_prompt="greet"), "greet")
        with self.assertRaises(PromptError):
            load_initial_user_prompt(initial_prompt="  ")

    def test_character_paths_resolved_relative_to_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                'characters_dir = "chars"\ntranscripts_dir = "/var/x"\ncontrol_socket = "run/c.sock"\n'
                'characters = ["greybeard"]\nplayer_cooldown_seconds = 0\ncontrol_group = "adm"\n'
            )
            cfg = load_config(path)
            self.assertEqual(cfg.characters_dir, str(Path(tmp) / "chars"))
            self.assertEqual(cfg.transcripts_dir, "/var/x")
            self.assertEqual(cfg.control_socket, str(Path(tmp) / "run/c.sock"))
            self.assertEqual(cfg.characters, ("greybeard",))
            self.assertEqual(cfg.player_cooldown_seconds, 0.0)
            self.assertEqual(cfg.control_group, "adm")
            for bad, msg in (("characters = \"x\"", "list"), ("player_cooldown_seconds = -1", ">= 0")):
                path.write_text(bad)
                with self.assertRaisesRegex(ConfigError, msg):
                    load_config(path)
