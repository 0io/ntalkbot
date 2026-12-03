import unittest

from ntalkbot.daemon import MAX_LIFE_S, TalkDaemon
from ntalkbot.protocol import Answer, CtlMessage, RequestType

SENDER = ("10.1.2.3", 40000)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def msg(kind, l_name="alice", r_name="bob", **kw):
    kw.setdefault("addr", ("10.1.2.3", 5555))
    kw.setdefault("ctl_addr", SENDER)
    kw.setdefault("pid", 42)
    return CtlMessage(type=kind, l_name=l_name, r_name=r_name, **kw)


class DaemonTableTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.accept = True
        self.clock = FakeClock()
        self.d = TalkDaemon(
            bot_names=["ntalkbot"],
            accept_call=lambda c: self.calls.append(c) or self.accept,
            allow_from=["10.0.0.0/8", "127.0.0.0/8"],
            clock=self.clock,
        )

    def test_invite_lookup_delete(self):
        invite = self.d.handle(msg(RequestType.LEAVE_INVITE), SENDER)
        self.assertEqual(invite.answer, Answer.SUCCESS)
        # Re-inviting with the same identity keeps the same id.
        self.assertEqual(self.d.handle(msg(RequestType.LEAVE_INVITE), SENDER).id_num, invite.id_num)

        found = self.d.handle(msg(RequestType.LOOK_UP, "bob", "alice", pid=7), SENDER)
        self.assertEqual(found.answer, Answer.SUCCESS)
        self.assertEqual(found.addr, ("10.1.2.3", 5555))
        self.assertEqual(found.id_num, invite.id_num)

        self.assertEqual(self.d.handle(msg(RequestType.LOOK_UP, "carol", "alice"), SENDER).answer, Answer.NOT_HERE)
        self.assertEqual(self.d.handle(msg(RequestType.DELETE, id_num=invite.id_num), SENDER).answer, Answer.SUCCESS)
        self.assertEqual(self.d.handle(msg(RequestType.DELETE, id_num=invite.id_num), SENDER).answer, Answer.NOT_HERE)
        self.assertEqual(self.d.handle(msg(RequestType.LOOK_UP, "bob", "alice"), SENDER).answer, Answer.NOT_HERE)

    def test_invitations_expire(self):
        self.d.handle(msg(RequestType.LEAVE_INVITE), SENDER)
        self.clock.now += MAX_LIFE_S + 1
        self.assertEqual(self.d.handle(msg(RequestType.LOOK_UP, "bob", "alice"), SENDER).answer, Answer.NOT_HERE)

    def test_bad_version_and_family(self):
        self.assertEqual(self.d.handle(msg(RequestType.LOOK_UP, vers=2), SENDER).answer, Answer.BADVERSION)
        self.assertEqual(self.d.handle(msg(RequestType.LOOK_UP, addr_family=10), SENDER).answer, Answer.BADADDR)
        self.assertEqual(
            self.d.handle(msg(RequestType.LOOK_UP, ctl_addr_family=10), SENDER).answer, Answer.BADCTLADDR
        )

    def test_unknown_request(self):
        self.assertEqual(self.d.handle(msg(9), SENDER).answer, Answer.UNKNOWN_REQUEST)

    def test_announce_for_other_user_is_not_here(self):
        self.assertEqual(self.d.handle(msg(RequestType.ANNOUNCE), SENDER).answer, Answer.NOT_HERE)
        self.assertEqual(self.calls, [])

    def test_announce_for_bot_accepts_and_dedupes(self):
        first = self.d.handle(msg(RequestType.ANNOUNCE, r_name="ntalkbot"), SENDER)
        self.assertEqual(first.answer, Answer.SUCCESS)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual((call.caller, call.caller_ip, call.addr), ("alice", "10.1.2.3", ("10.1.2.3", 5555)))

        # Retransmission with the same id: no second call.
        self.d.handle(msg(RequestType.ANNOUNCE, r_name="ntalkbot"), SENDER)
        self.assertEqual(len(self.calls), 1)
        # Re-ring with a newer id: offered again (BotServer dedupes active sessions).
        again = self.d.handle(msg(RequestType.ANNOUNCE, r_name="ntalkbot", id_num=first.id_num + 1), SENDER)
        self.assertEqual(again.answer, Answer.SUCCESS)
        self.assertEqual(len(self.calls), 2)

    def test_announce_refused_when_busy(self):
        self.accept = False
        self.assertEqual(self.d.handle(msg(RequestType.ANNOUNCE, r_name="ntalkbot"), SENDER).answer, Answer.FAILED)
        # A retransmission of the refused request is re-evaluated, not waved through.
        self.accept = True
        self.assertEqual(self.d.handle(msg(RequestType.ANNOUNCE, r_name="ntalkbot"), SENDER).answer, Answer.SUCCESS)
        self.assertEqual(len(self.calls), 2)

    def test_announce_from_disallowed_network(self):
        sender = ("203.0.113.9", 1)
        m = msg(RequestType.ANNOUNCE, r_name="ntalkbot", addr=("203.0.113.9", 5555))
        self.assertEqual(self.d.handle(m, sender).answer, Answer.PERMISSION_DENIED)
        self.assertEqual(self.calls, [])

    def test_announce_cannot_redirect_to_third_host(self):
        m = msg(RequestType.ANNOUNCE, r_name="ntalkbot", addr=("10.9.9.9", 22))
        self.assertEqual(self.d.handle(m, SENDER).answer, Answer.BADADDR)
        self.assertEqual(self.calls, [])

    def test_announce_with_unset_addr_uses_sender(self):
        m = msg(RequestType.ANNOUNCE, r_name="ntalkbot", addr=("0.0.0.0", 6000))
        self.assertEqual(self.d.handle(m, SENDER).answer, Answer.SUCCESS)
        self.assertEqual(self.calls[0].addr, ("10.1.2.3", 6000))
