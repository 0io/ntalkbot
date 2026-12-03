"""A talk daemon (talkd replacement) that answers calls addressed to the bot.

It keeps the standard invitation table, so ordinary LEAVE_INVITE / LOOK_UP /
DELETE traffic works as with in.ntalkd (including ``ntalkbot call`` from the
same host).  An ANNOUNCE for one of the bot's names is answered by connecting
straight back to the caller instead of printing a banner on a terminal, so no
utmp entry or tty is needed.  ANNOUNCEs for anybody else get NOT_HERE.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from ntalkbot.protocol import (
    AF_INET_WIRE,
    TALK_VERSION,
    Address,
    Answer,
    CtlMessage,
    CtlResponse,
    ProtocolError,
    RequestType,
)

logger = logging.getLogger(__name__)

MAX_LIFE_S = 60.0  # same invitation lifetime as netkit talkd


@dataclass(frozen=True)
class IncomingCall:
    caller: str
    caller_ip: str
    addr: Address
    callee: str

    @property
    def label(self) -> str:
        return f"{self.caller}@{self.caller_ip}"


@dataclass
class _Entry:
    msg: CtlMessage
    id_num: int
    stamp: float


AcceptCall = Callable[[IncomingCall], bool]


class TalkDaemon:
    def __init__(
        self,
        *,
        bot_names: Iterable[str],
        accept_call: AcceptCall,
        allow_from: Iterable[str] = ("0.0.0.0/0",),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bot_names = {name[:11] for name in bot_names}
        self._accept_call = accept_call
        self._allow = [ipaddress.ip_network(net, strict=False) for net in allow_from]
        self._clock = clock
        self._table: list[_Entry] = []
        self._next_id = 0
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()

    # -- invitation table -------------------------------------------------

    def _new_id(self) -> int:
        self._next_id = (self._next_id + 1) & 0x7FFFFFFF or 1
        return self._next_id

    def _expire(self) -> None:
        now = self._clock()
        self._table = [e for e in self._table if now - e.stamp <= MAX_LIFE_S]

    def _find_request(self, msg: CtlMessage) -> Optional[_Entry]:
        for entry in self._table:
            if (
                entry.msg.type == msg.type
                and entry.msg.l_name == msg.l_name
                and entry.msg.r_name == msg.r_name
                and entry.msg.pid == msg.pid
            ):
                entry.stamp = self._clock()
                return entry
        return None

    def _find_match(self, msg: CtlMessage) -> Optional[_Entry]:
        for entry in self._table:
            if (
                entry.msg.type == RequestType.LEAVE_INVITE
                and entry.msg.l_name == msg.r_name
                and entry.msg.r_name == msg.l_name
            ):
                return entry
        return None

    def _insert(self, msg: CtlMessage) -> _Entry:
        entry = _Entry(msg=msg, id_num=self._new_id(), stamp=self._clock())
        self._table.append(entry)
        return entry

    # -- request processing -----------------------------------------------

    def _allowed(self, ip: str) -> bool:
        address = ipaddress.ip_address(ip)
        return any(address in net for net in self._allow)

    def handle(self, msg: CtlMessage, sender: Address) -> CtlResponse:
        response = CtlResponse(type=int(msg.type), answer=Answer.SUCCESS)
        if msg.vers != TALK_VERSION:
            response.answer = Answer.BADVERSION
            return response
        if msg.addr_family != AF_INET_WIRE:
            response.answer = Answer.BADADDR
            return response
        if msg.ctl_addr_family != AF_INET_WIRE:
            response.answer = Answer.BADCTLADDR
            return response

        with self._lock:
            self._expire()
            if msg.type == RequestType.LEAVE_INVITE:
                entry = self._find_request(msg) or self._insert(msg)
                response.id_num = entry.id_num
            elif msg.type == RequestType.LOOK_UP:
                entry = self._find_match(msg)
                if entry is None:
                    response.answer = Answer.NOT_HERE
                else:
                    response.id_num = entry.id_num
                    response.addr = entry.msg.addr
            elif msg.type == RequestType.DELETE:
                before = len(self._table)
                self._table = [e for e in self._table if e.id_num != msg.id_num]
                if len(self._table) == before:
                    response.answer = Answer.NOT_HERE
            elif msg.type == RequestType.ANNOUNCE:
                self._announce(msg, sender, response)
            else:
                response.answer = Answer.UNKNOWN_REQUEST
        return response

    def _announce(self, msg: CtlMessage, sender: Address, response: CtlResponse) -> None:
        if msg.r_name not in self.bot_names:
            response.answer = Answer.NOT_HERE
            return
        sender_ip = sender[0]
        if not self._allowed(sender_ip):
            logger.warning("refusing talk request from %s@%s (not in allow_from)", msg.l_name, sender_ip)
            response.answer = Answer.PERMISSION_DENIED
            return
        addr_ip, addr_port = msg.addr
        if addr_ip == "0.0.0.0":
            addr_ip = sender_ip
        if addr_ip != sender_ip:
            # Never let a datagram steer us into connecting to a third host.
            logger.warning(
                "refusing talk request from %s@%s: rendezvous address %s does not match sender",
                msg.l_name,
                sender_ip,
                addr_ip,
            )
            response.answer = Answer.BADADDR
            return

        entry = self._find_request(msg)
        if entry is not None and msg.id_num <= entry.id_num:
            # Duplicate/retransmitted announcement for a call already handled.
            response.id_num = entry.id_num
            return
        if entry is None:
            entry = self._insert(msg)
        else:
            entry.id_num = self._new_id()
        response.id_num = entry.id_num

        call = IncomingCall(caller=msg.l_name, caller_ip=sender_ip, addr=(addr_ip, addr_port), callee=msg.r_name)
        if not self._accept_call(call):
            response.answer = Answer.FAILED
            # Forget refused requests so a retry is judged afresh instead of
            # being mistaken for a retransmission of an accepted one.
            self._table.remove(entry)

    # -- UDP server -------------------------------------------------------

    def bind(self, host: str = "0.0.0.0", port: int = 518) -> Address:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((host, port))
        self._sock = sock
        return sock.getsockname()

    def serve_forever(self) -> None:
        if self._sock is None:
            raise RuntimeError("bind() first")
        self._sock.settimeout(0.5)
        while not self._stop.is_set():
            try:
                data, sender = self._sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                raise
            try:
                msg = CtlMessage.unpack(data)
            except ProtocolError as exc:
                logger.debug("ignoring malformed datagram from %s: %s", sender, exc)
                continue
            logger.debug("%s from %s: %s -> %s", getattr(msg.type, "name", msg.type), sender, msg.l_name, msg.r_name)
            response = self.handle(msg, sender)
            try:
                # Reply to where the datagram came from; ctl_addr may be wrong behind NAT.
                self._sock.sendto(response.pack(), sender)
            except OSError as exc:
                logger.debug("could not reply to %s: %s", sender, exc)

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            self._sock.close()
