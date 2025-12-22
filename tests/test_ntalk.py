import unittest

from ntalkbot.ntalk import NTalkSession


class StubSessionTests(unittest.TestCase):
    def test_stub_session_echoes(self) -> None:
        session = NTalkSession(stub=True)
        session.start()
        try:
            session.send_text("hello")
            received = session.receive_text(timeout=1.0)
            self.assertIsNotNone(received)
            self.assertEqual(received.text, "stub: hello")
        finally:
            session.stop()


if __name__ == "__main__":
    unittest.main()
