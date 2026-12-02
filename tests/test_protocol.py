import unittest

from ntalkbot.protocol import (
    CTL_MSG_SIZE,
    CTL_RESPONSE_SIZE,
    Answer,
    CtlMessage,
    CtlResponse,
    ProtocolError,
    RequestType,
)


class ProtocolTests(unittest.TestCase):
    def test_sizes_match_c_structs(self):
        self.assertEqual(CTL_MSG_SIZE, 84)
        self.assertEqual(CTL_RESPONSE_SIZE, 24)

    def test_message_layout(self):
        msg = CtlMessage(
            type=RequestType.ANNOUNCE,
            l_name="alice",
            r_name="ntalkbot",
            addr=("10.0.0.5", 0x1234),
            ctl_addr=("10.0.0.5", 0x5678),
            id_num=7,
            pid=99,
            r_tty="pts/3",
        )
        raw = msg.pack()
        self.assertEqual(len(raw), 84)
        self.assertEqual(raw[0:2], b"\x01\x03")  # vers, type
        self.assertEqual(raw[4:8], b"\x00\x00\x00\x07")  # id_num big-endian
        self.assertEqual(raw[8:14], b"\x00\x02\x12\x34\x0a\x00")  # family, port, ip...
        self.assertEqual(raw[44:56], b"alice" + b"\0" * 7)
        self.assertEqual(CtlMessage.unpack(raw), msg)

    def test_names_are_truncated_and_nul_terminated(self):
        raw = CtlMessage(RequestType.LOOK_UP, "averyveryverylongname", "b").pack()
        self.assertEqual(raw[44:56], b"averyveryve\0")

    def test_response_roundtrip(self):
        resp = CtlResponse(type=1, answer=Answer.NOT_HERE, id_num=3, addr=("127.0.0.1", 4000))
        self.assertEqual(CtlResponse.unpack(resp.pack()), resp)

    def test_short_datagrams_rejected(self):
        with self.assertRaises(ProtocolError):
            CtlMessage.unpack(b"\x01" * 10)
        with self.assertRaises(ProtocolError):
            CtlResponse.unpack(b"\x01" * 10)

    def test_unknown_answer_maps_to_failed(self):
        raw = bytearray(CtlResponse(type=0, answer=Answer.SUCCESS).pack())
        raw[2] = 200
        self.assertEqual(CtlResponse.unpack(bytes(raw)).answer, Answer.FAILED)
