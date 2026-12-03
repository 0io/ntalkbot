"""Wire format of the BSD 4.3+ ``ntalk`` control protocol (UDP port 518).

A talk session is set up by exchanging fixed-size ``CTL_MSG`` datagrams with
talk daemons, then carried over a plain TCP stream.  Every field is in network
byte order.  Layout (84 bytes)::

    u_char   vers          protocol version (1)
    u_char   type          LEAVE_INVITE / LOOK_UP / DELETE / ANNOUNCE
    u_char   answer        unused in requests
    u_char   pad
    u_int32  id_num
    osockaddr addr         TCP rendezvous address of the requester
    osockaddr ctl_addr     UDP address the daemon replies to
    int32    pid
    char     l_name[12]    caller's login name
    char     r_name[12]    callee's login name
    char     r_tty[16]     callee's tty (optional)

``CTL_RESPONSE`` is the first 24 bytes of the same shape (vers, type, answer,
pad, id_num, addr).  ``osockaddr`` is a 16-byte BSD ``sockaddr`` whose family
is a big-endian u_short followed by a ``sockaddr_in`` style port and address.
"""

from __future__ import annotations

import enum
import socket
import struct
from dataclasses import dataclass, field

TALK_VERSION = 1
NAME_SIZE = 12
TTY_SIZE = 16
AF_INET_WIRE = 2  # BSD/Linux AF_INET, sent big-endian on the wire

Address = tuple[str, int]


class RequestType(enum.IntEnum):
    LEAVE_INVITE = 0
    LOOK_UP = 1
    DELETE = 2
    ANNOUNCE = 3


class Answer(enum.IntEnum):
    SUCCESS = 0
    NOT_HERE = 1
    FAILED = 2
    MACHINE_UNKNOWN = 3
    PERMISSION_DENIED = 4
    UNKNOWN_REQUEST = 5
    BADVERSION = 6
    BADADDR = 7
    BADCTLADDR = 8


ANSWER_TEXT = {
    Answer.SUCCESS: "success",
    Answer.NOT_HERE: "your party is not logged on",
    Answer.FAILED: "target machine is too confused to talk to us",
    Answer.MACHINE_UNKNOWN: "target machine does not recognize us",
    Answer.PERMISSION_DENIED: "your party is refusing messages",
    Answer.UNKNOWN_REQUEST: "target machine can not handle remote talk",
    Answer.BADVERSION: "target machine indicates protocol mismatch",
    Answer.BADADDR: "target machine indicates protocol botch (addr)",
    Answer.BADCTLADDR: "target machine indicates protocol botch (ctl_addr)",
}

_SOCKADDR = struct.Struct("!HH4s8x")
_CTL_MSG = struct.Struct("!BBBxI16s16si12s12s16s")
_CTL_RESPONSE = struct.Struct("!BBBxI16s")

CTL_MSG_SIZE = _CTL_MSG.size  # 84
CTL_RESPONSE_SIZE = _CTL_RESPONSE.size  # 24


class ProtocolError(ValueError):
    """Raised when a datagram cannot be decoded."""


def pack_sockaddr(addr: Address, family: int = AF_INET_WIRE) -> bytes:
    ip, port = addr
    return _SOCKADDR.pack(family, port, socket.inet_aton(ip))


def unpack_sockaddr(data: bytes) -> tuple[int, Address]:
    family, port, raw_ip = _SOCKADDR.unpack(data)
    return family, (socket.inet_ntoa(raw_ip), port)


def _pack_name(value: str, size: int) -> bytes:
    # Leave room for the terminating NUL that C implementations expect.
    return value.encode("ascii", errors="replace")[: size - 1]


def _unpack_name(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("ascii", errors="replace")


@dataclass
class CtlMessage:
    type: RequestType
    l_name: str
    r_name: str
    addr: Address = ("0.0.0.0", 0)
    ctl_addr: Address = ("0.0.0.0", 0)
    id_num: int = 0
    pid: int = 0
    r_tty: str = ""
    vers: int = TALK_VERSION
    addr_family: int = AF_INET_WIRE
    ctl_addr_family: int = AF_INET_WIRE

    def pack(self) -> bytes:
        return _CTL_MSG.pack(
            self.vers,
            int(self.type),
            0,
            self.id_num & 0xFFFFFFFF,
            pack_sockaddr(self.addr, self.addr_family),
            pack_sockaddr(self.ctl_addr, self.ctl_addr_family),
            self.pid,
            _pack_name(self.l_name, NAME_SIZE),
            _pack_name(self.r_name, NAME_SIZE),
            _pack_name(self.r_tty, TTY_SIZE),
        )

    @classmethod
    def unpack(cls, data: bytes) -> "CtlMessage":
        if len(data) < CTL_MSG_SIZE:
            raise ProtocolError(f"short CTL_MSG ({len(data)} bytes)")
        vers, type_, _answer, id_num, addr, ctl_addr, pid, l_name, r_name, r_tty = _CTL_MSG.unpack(
            data[:CTL_MSG_SIZE]
        )
        addr_family, addr_value = unpack_sockaddr(addr)
        ctl_family, ctl_value = unpack_sockaddr(ctl_addr)
        try:
            request_type = RequestType(type_)
        except ValueError:
            request_type = type_  # type: ignore[assignment]  # answered with UNKNOWN_REQUEST
        return cls(
            type=request_type,
            l_name=_unpack_name(l_name),
            r_name=_unpack_name(r_name),
            addr=addr_value,
            ctl_addr=ctl_value,
            id_num=id_num,
            pid=pid,
            r_tty=_unpack_name(r_tty),
            vers=vers,
            addr_family=addr_family,
            ctl_addr_family=ctl_family,
        )


@dataclass
class CtlResponse:
    type: int
    answer: Answer
    id_num: int = 0
    addr: Address = ("0.0.0.0", 0)
    vers: int = TALK_VERSION
    addr_family: int = field(default=AF_INET_WIRE)

    def pack(self) -> bytes:
        return _CTL_RESPONSE.pack(
            self.vers,
            int(self.type),
            int(self.answer),
            self.id_num & 0xFFFFFFFF,
            pack_sockaddr(self.addr, self.addr_family),
        )

    @classmethod
    def unpack(cls, data: bytes) -> "CtlResponse":
        if len(data) < CTL_RESPONSE_SIZE:
            raise ProtocolError(f"short CTL_RESPONSE ({len(data)} bytes)")
        vers, type_, answer, id_num, addr = _CTL_RESPONSE.unpack(data[:CTL_RESPONSE_SIZE])
        family, addr_value = unpack_sockaddr(addr)
        try:
            answer_value = Answer(answer)
        except ValueError:
            answer_value = Answer.FAILED
        return cls(
            type=type_, answer=answer_value, id_num=id_num, addr=addr_value, vers=vers, addr_family=family
        )
