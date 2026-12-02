import socket
import threading
import unittest

from ntalkbot.connection import OUR_EDIT_CHARS, IncomingText, TalkConnection


class IncomingTextTests(unittest.TestCase):
    def test_lines_and_partial(self):
        t = IncomingText()
        t.feed(b"hello\nwor")
        self.assertTrue(t.has_complete_lines)
        self.assertTrue(t.has_partial_line)
        self.assertEqual(t.take(), "hello\nwor")
        self.assertFalse(t.has_complete_lines or t.has_partial_line)

    def test_crlf_is_one_break(self):
        t = IncomingText()
        t.feed(b"a\r\nb\rc\n")
        self.assertEqual(t.take(), "a\nb\nc")

    def test_edit_characters(self):
        t = IncomingText()
        t.set_edit_chars(b"\x08\x15\x17")
        t.feed(b"helo\x08lo")  # erase
        t.feed(b" junk\x7f\x7f\x7f\x7fthere\n")  # DEL also erases
        t.feed(b"oops\x15fine ")  # kill line
        t.feed(b"bad words\x17ok\n")  # word erase
        self.assertEqual(t.take(), "hello there\nfine bad ok")

    def test_control_and_high_bytes(self):
        t = IncomingText()
        t.feed(b"a\x07b\x0cc\xc3\xa9\n")
        self.assertEqual(t.take(), "abc??")

    def test_blank_lines_ignored(self):
        t = IncomingText()
        t.feed(b"\n\n   \n")
        self.assertFalse(t.has_complete_lines)
        self.assertEqual(t.take(), "")


class TalkConnectionTests(unittest.TestCase):
    def test_handshake_send_recv_close(self):
        a, b = socket.socketpair()
        conn = TalkConnection(a, "peer")
        b.sendall(b"\x08\x15")  # split across two writes
        threading.Timer(0.05, lambda: b.sendall(b"\x17")).start()
        conn.handshake(timeout=2)
        self.assertEqual(conn.peer_edit_chars, b"\x08\x15\x17")
        self.assertEqual(b.recv(3), OUR_EDIT_CHARS)

        self.assertEqual(conn.recv(timeout=0.05), b"")  # timeout
        b.sendall(b"hi")
        self.assertEqual(conn.recv(timeout=1), b"hi")
        self.assertTrue(conn.type_text("ok", 10000))
        self.assertEqual(b.recv(10), b"ok")
        b.close()
        self.assertIsNone(conn.recv(timeout=1))
        self.assertTrue(conn.closed)
        self.assertFalse(conn.send("x"))
        conn.close()

    def test_handshake_peer_hangs_up(self):
        a, b = socket.socketpair()
        conn = TalkConnection(a, "peer")
        b.close()
        with self.assertRaises(OSError):
            conn.handshake(timeout=1)
