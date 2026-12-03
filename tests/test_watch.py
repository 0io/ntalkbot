import io
import unittest

from ntalkbot.watch import WatchView, run


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


EV = {"id": "3f9a1c", "character": "greybeard", "peer": "alice@ctfbox", "ts": "2026-12-03T19:00:00+00:00"}


def ev(kind, **fields):
    return {**EV, "event": kind, **fields}


class WatchViewTests(unittest.TestCase):
    def test_plain_output_for_pipes(self):
        out = io.StringIO()
        events = [
            {"ok": True, "watching": "all", "calls": []},
            ev("start", direction="incoming", peer="alice@ctfbox"),
            ev("typing", text="hel"),  # not shown when not a terminal
            ev("player", text="hello"),
            ev("character", text="who are you", retracted=["you ninny"]),
            ev("dm_whisper", text="be nicer", act=True),
            ev("flag_revealed"),
            ev("end", turns=1),
            ev("closed"),
        ]
        self.assertEqual(run(iter(events), WatchView(out)), 0)
        text = out.getvalue()
        self.assertNotIn("\033[", text)
        self.assertNotIn("typing", text)
        self.assertIn("3f9a1c alice> hello", text)
        self.assertIn("greybeard< who are you   [typed then erased: you ninny]", text)
        self.assertIn("DM whisper (act now): be nicer", text)
        self.assertIn("*** FLAG REVEALED by greybeard to alice@ctfbox ***", text)
        self.assertIn("call ended after 1 player turns", text)

    def test_terminal_shows_typing_status_line(self):
        out = FakeTTY()
        view = WatchView(out, color=False, show_id=False)
        view.hello({"ok": True, "watching": {"id": "3f9a1c", "character": "greybeard", "direction": "outgoing",
                                             "peer": "alice@ctfbox", "state": "live"},
                    "history": [["YOU", "who goes there"], ["PLAYER", "me"]]})
        view.event(ev("typing", text="just an int"))
        self.assertTrue(out.getvalue().endswith("typing: alice: just an int_"))
        view.event(ev("player", text="just an intern"))
        self.assertTrue(out.getvalue().endswith("alice> just an intern\n"))
        self.assertIn("(earlier) greybeard: who goes there", out.getvalue())
        self.assertIn("(earlier) alice: me", out.getvalue())

    def test_error_response(self):
        out = io.StringIO()
        self.assertEqual(run(iter([{"ok": False, "error": "no unique call"}]), WatchView(out)), 1)
