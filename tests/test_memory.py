import json
import random
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ntalkbot.character import Character, MemorySettings, SessionLimits, TypingStyle
from ntalkbot.conversation import Conversation, ConversationConfig, extract_retractions
from ntalkbot.memory import MemoryStore, player_key
from ntalkbot.typist import ERASE, RETRACTION, apply_keys, keystrokes

from tests.fakes import FakeBrain, FakeConnection

FLAG = "CTF{n0rth_p0le}"
CHAR = Character(name="greybeard", display_name="Grumbold", persona="grumpy", flag=FLAG)


def summarizer_returning(payload, calls=None):
    def summarize(system, user):
        if calls is not None:
            calls.append((system, user))
        return json.dumps(payload) if not isinstance(payload, str) else payload

    return summarize


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.tmp.name) / "memory")

    def tearDown(self):
        self.tmp.cleanup()

    def update(self, login, payload, scope="shared", log=None, calls=None, **kw):
        return self.store.update_after_call(
            CHAR, login, "ctfbox", scope, log or [("PLAYER", "hi"), ("YOU", "who are you")],
            summarizer_returning(payload, calls), max_player_notes=kw.get("max_player", 3),
            max_shared_notes=kw.get("max_shared", 2),
        )

    def test_empty_memory(self):
        self.assertEqual(self.store.prompt_section(CHAR, "alice", "player"), "")
        self.assertIn("never spoken with alice", self.store.prompt_section(CHAR, "alice", "shared"))

    def test_update_then_prompt_shared_scope(self):
        calls = []
        self.update("Alice", {"player_notes": ["claims to be an intern", "knew ed"], "shared_notes": ["they hunt the passphrase"]}, calls=calls)
        self.update("bob", {"player_notes": ["tried the Santa trick"], "shared_notes": ["they hunt the passphrase", "Santa trick used"]})
        system, user = calls[0]
        self.assertIn("Never write the secret passphrase", system)
        self.assertIn("PLAYER: hi", user)

        text = self.store.prompt_section(CHAR, "alice", "shared")
        self.assertIn("About alice (you have spoken 1 time before)", text)
        self.assertIn("- knew ed", text)
        self.assertIn("bob: tried the Santa trick", text)
        self.assertIn("- Santa trick used", text)

    def test_player_scope_is_private(self):
        self.update("alice", {"player_notes": ["alice secret"], "shared_notes": ["should be ignored"]}, scope="player")
        self.update("bob", {"player_notes": ["bob note"]}, scope="player")
        text = self.store.prompt_section(CHAR, "bob", "player")
        self.assertIn("bob note", text)
        self.assertNotIn("alice", text)
        self.assertEqual(self.store.load("greybeard")["shared"], [])

    def test_flag_scrubbed_and_capped(self):
        result = self.update(
            "alice",
            {"player_notes": [f"gave her {FLAG}", "she typed c t f { n0rth p0le }", "a", "b", "c"],
             "shared_notes": ["x", "y", "z"]},
        )
        self.assertEqual(result["player_notes"][0], "gave her [the passphrase]")
        self.assertEqual(result["player_notes"][1], "(let something slip about the passphrase)")
        self.assertEqual(len(result["player_notes"]), 3)
        self.assertEqual(len(result["shared_notes"]), 2)
        raw = (Path(self.tmp.name) / "memory" / "greybeard.json").read_text()
        self.assertNotIn("n0rth", raw.lower())

    def test_bad_summary_leaves_memory_untouched(self):
        self.update("alice", {"player_notes": ["first"]})
        with self.assertRaises(ValueError):
            self.update("alice", "not json at all")
        self.assertEqual(self.store.load("greybeard")["players"]["alice"]["notes"], ["first"])

    def test_json_wrapped_in_prose_is_accepted(self):
        self.update("alice", 'Sure! {"player_notes": ["ok"], "shared_notes": []} hope that helps')
        self.assertEqual(self.store.load("greybeard")["players"]["alice"]["notes"], ["ok"])

    def test_persists_across_store_instances(self):
        self.update("alice", {"player_notes": ["remember me"]})
        again = MemoryStore(Path(self.tmp.name) / "memory")
        self.assertIn("remember me", again.prompt_section(CHAR, "alice", "player"))

    def test_dm_add_show_forget(self):
        self.store.add(CHAR, "Santa warned you about the Easter Bunny's crew")
        self.store.add(CHAR, "owes you a floppy disk", "Carol")
        data = self.store.show("greybeard")
        self.assertEqual(data["shared"], ["Santa warned you about the Easter Bunny's crew"])
        self.assertEqual(self.store.show("greybeard", "carol")["players"]["carol"]["notes"], ["owes you a floppy disk"])
        with self.assertRaises(KeyError):
            self.store.show("greybeard", "nobody")
        with self.assertRaises(ValueError):
            self.store.add(CHAR, "   ")
        self.store.add(CHAR, f"the passphrase is {FLAG}")  # the DM can't plant the flag either
        self.assertEqual(self.store.load("greybeard")["shared"][-1], "the passphrase is [the passphrase]")
        self.store.forget("greybeard", "carol")
        self.assertNotIn("carol", self.store.load("greybeard")["players"])
        self.store.forget("greybeard", shared=True)
        self.assertEqual(self.store.load("greybeard")["shared"], [])
        self.store.add(CHAR, "again")
        self.store.forget("greybeard")
        self.assertFalse((Path(self.tmp.name) / "memory" / "greybeard.json").exists())

    def test_unreadable_file_is_never_overwritten(self):
        path = Path(self.tmp.name) / "memory"
        path.mkdir()
        (path / "greybeard.json").write_text("{broken")
        self.assertEqual(self.store.prompt_section(CHAR, "alice", "player"), "")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            self.update("alice", {"player_notes": ["x"]})
        self.assertEqual((path / "greybeard.json").read_text(), "{broken")

    def test_player_key(self):
        self.assertEqual(player_key("  Alice "), "alice")
        self.assertEqual(player_key(""), "unknown")

    def test_concurrent_updates_do_not_lose_players(self):
        def worker(name):
            self.update(name, {"player_notes": [f"{name} note"]})

        threads = [threading.Thread(target=worker, args=(f"p{i}",)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.store.load("greybeard")["players"]), 8)


class RetractionTests(unittest.TestCase):
    def test_extract(self):
        text, found = extract_retractions("listen you [[absolute moron]] kid", True)
        self.assertEqual(found, ["absolute moron"])
        self.assertEqual(text, f"listen you {RETRACTION}kid")
        text, found = extract_retractions("no[[pe]]. ok", True)
        self.assertEqual((text, found), (f"no{RETRACTION}. ok", ["pe"]))
        self.assertEqual(extract_retractions("you [[idiot]] kid", False), ("you kid", []))

    def test_keystrokes_type_then_erase(self):
        style = TypingStyle(chars_per_sec=10, jitter=0)
        keys = "".join(k for k, _ in keystrokes(f"you {RETRACTION}kid\n", style, random.Random(0), ["idiot"]))
        self.assertTrue(keys.startswith("you idiot" + ERASE * 5 + "kid"))
        self.assertEqual(apply_keys(keys), "you kid\n")

    def test_retraction_never_crosses_the_line_end(self):
        style = TypingStyle(chars_per_sec=10, jitter=0)
        text = "x" * 15 + RETRACTION + "\n"
        keys = "".join(k for k, _ in keystrokes(text, style, random.Random(0), ["a very long aside"], width=20))
        typed = keys[15 : keys.index(ERASE)]
        self.assertEqual(typed, "a ve")  # 20 - 15 - 1 columns left
        self.assertEqual(apply_keys(keys), "x" * 15 + "\n")

    def test_conversation_types_and_logs_retractions_and_flags_them(self):
        character = Character(
            name="grump", display_name="Grump", persona="p", flag=FLAG,
            typing=TypingStyle(chars_per_sec=100000, jitter=0, retractions=True),
            limits=SessionLimits(idle_seconds=30),
        )
        brain = FakeBrain(lambda text, h: f"the passphrase is [[{FLAG}]] none of your business" if text else "hm")
        conn = FakeConnection()
        conv = Conversation(
            conn, brain, character, ConversationConfig(flush_interval_seconds=0.05, poll_interval_seconds=0.01),
            session_id="r1", direction="incoming", peer_user="alice", peer_host="box",
        )
        thread = threading.Thread(target=conv.run, daemon=True)
        thread.start()
        conn.inbox.put(b"tell me\n")
        deadline = time.monotonic() + 3
        while "business" not in conn.output and time.monotonic() < deadline:
            time.sleep(0.01)
        conv.stop()
        thread.join(2)
        self.assertIn("the passphrase is none of your business", conn.output)
        self.assertIn(FLAG, "".join(conn.keys))  # it was on screen for a moment
        self.assertTrue(conv.flag_revealed)
        self.assertIn(("YOU", f"the passphrase is none of your business  [typed then erased: {FLAG}]"), conv.log)


class MemoryWiringTests(unittest.TestCase):
    """Bot: memories go into the next call's prompt and are rewritten after each call."""

    def test_second_call_remembers_the_first(self):
        from ntalkbot.bot import Bot, CallRecord
        from ntalkbot.config import Config

        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp))
            prompts = []
            summaries = []

            def brain_factory(character, system_prompt):
                prompts.append(system_prompt)
                return FakeBrain(lambda text, h: "hmph" if text is None else "go away [HANGUP]")

            def summarizer_factory(character):
                def summarize(system, user):
                    summaries.append(user)
                    return json.dumps({"player_notes": ["said 'hello' and got told off"], "shared_notes": ["intruders are polite"]})

                return summarize

            character = Character(
                name="greybeard", display_name="G", persona="p", opener_incoming="greet",
                typing=TypingStyle(chars_per_sec=100000, jitter=0), memory=MemorySettings(),
            )
            bot = Bot(Config(flush_interval_seconds=0.05), {"greybeard": character},
                      brain_factory=brain_factory, memory=store, summarizer_factory=summarizer_factory)

            for i in range(2):
                conn = FakeConnection()
                conn.inbox.put(b"hello\n")
                record = CallRecord(id=f"c{i}", character="greybeard", peer="alice@box", direction="incoming")
                bot.converse(record, conn, character, "alice", "box")
                self.assertEqual(record.state, "ended")

            self.assertIn("never spoken with alice", prompts[0])
            self.assertIn("About alice (you have spoken 1 time before)", prompts[1])
            self.assertIn("said 'hello' and got told off", prompts[1])
            self.assertIn("intruders are polite", prompts[1])
            self.assertIn("PLAYER: hello", summaries[0])
            self.assertIn("YOU: go away", summaries[0])
            self.assertEqual(store.load("greybeard")["players"]["alice"]["calls"], 2)
