"""Talk control-protocol client: rendezvous with a peer the way talk(1) does."""

from __future__ import annotations

import logging
import os
import socket
import time
from typing import Callable, Optional

from ntalkbot.connection import TalkConnection
from ntalkbot.protocol import (
    ANSWER_TEXT,
    Address,
    Answer,
    CtlMessage,
    CtlResponse,
    ProtocolError,
    RequestType,
)

logger = logging.getLogger(__name__)

TALK_PORT = 518
RING_WAIT_S = 30.0  # talk(1) re-announces every 30 seconds


class TalkError(RuntimeError):
    """The peer could not be reached through the talk daemons."""


def resolve_host(host: str) -> str:
    try:
        return socket.gethostbyname(host)
    except OSError as exc:
        raise TalkError(f"cannot resolve host {host!r}: {exc}") from exc


def local_ip_for(remote_ip: str) -> str:
    """The local address the kernel would use to reach ``remote_ip``."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((remote_ip, 9))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def parse_peer(spec: str) -> tuple[str, str]:
    """Split ``user@host`` (or ``host!user``, ``host:user``, bare ``user``)."""
    for sep in ("@",):
        if sep in spec:
            user, host = spec.split(sep, 1)
            return user, host
    for sep in ("!", ":"):
        if sep in spec:
            host, user = spec.split(sep, 1)
            return user, host
    return spec, "localhost"


class ControlClient:
    """Sends CTL_MSG requests to talk daemons and waits for the replies."""

    def __init__(self, *, port: int = TALK_PORT, timeout_s: float = 2.0, retries: int = 3) -> None:
        self.port = port
        self.timeout_s = timeout_s
        self.retries = retries
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("0.0.0.0", 0))
        self._ctl_port = self._sock.getsockname()[1]

    def close(self) -> None:
        self._sock.close()

    def transact(self, daemon_ip: str, msg: CtlMessage) -> CtlResponse:
        msg.ctl_addr = (local_ip_for(daemon_ip), self._ctl_port)
        payload = msg.pack()
        for attempt in range(1, self.retries + 1):
            self._sock.sendto(payload, (daemon_ip, self.port))
            deadline = time.monotonic() + self.timeout_s
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._sock.settimeout(remaining)
                try:
                    data, _ = self._sock.recvfrom(1024)
                except socket.timeout:
                    break
                try:
                    response = CtlResponse.unpack(data)
                except ProtocolError:
                    continue
                # Drop stale replies to earlier retransmissions of other requests.
                if response.type == int(msg.type):
                    return response
            logger.debug("no reply from talk daemon %s (attempt %d)", daemon_ip, attempt)
        raise TalkError(f"no answer from the talk daemon on {daemon_ip}:{self.port}")

    def delete(self, daemon_ip: str, msg: CtlMessage) -> None:
        """Best-effort cleanup of an invitation; failures are only logged."""
        try:
            self.transact(daemon_ip, msg)
        except TalkError as exc:
            logger.debug("DELETE %d on %s failed: %s", msg.id_num, daemon_ip, exc)


def call(
    peer_user: str,
    peer_host: str,
    *,
    my_name: str,
    peer_tty: str = "",
    port: int = TALK_PORT,
    local_daemon: str = "127.0.0.1",
    timeout_s: float = 120.0,
    on_ring: Optional[Callable[[int], None]] = None,
) -> TalkConnection:
    """Connect to ``peer_user@peer_host`` exactly as talk(1) would.

    First ask the peer's daemon whether the peer has already invited us; if so
    connect straight to them.  Otherwise leave an invitation with our local
    daemon, have the peer's daemon announce us on their terminal, and wait for
    them to connect, re-announcing every 30 seconds.
    """
    remote_ip = resolve_host(peer_host)
    local_daemon_ip = resolve_host(local_daemon)
    peer_label = f"{peer_user}@{peer_host}"
    ctl = ControlClient(port=port)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind(("0.0.0.0", 0))
        listener.listen(5)
        my_addr: Address = (local_ip_for(remote_ip), listener.getsockname()[1])

        def message(kind: RequestType, id_num: int = 0) -> CtlMessage:
            return CtlMessage(
                type=kind,
                l_name=my_name,
                r_name=peer_user,
                r_tty=peer_tty,
                addr=my_addr,
                id_num=id_num,
                pid=os.getpid(),
            )

        # 1. Has the peer already invited us?
        lookup = ctl.transact(remote_ip, message(RequestType.LOOK_UP))
        if lookup.answer == Answer.SUCCESS:
            target_ip = lookup.addr[0] if lookup.addr[0] != "0.0.0.0" else remote_ip
            try:
                sock = socket.create_connection((target_ip, lookup.addr[1]), timeout=10)
            except OSError as exc:
                logger.info("pending invitation from %s is stale (%s); inviting instead", peer_label, exc)
            else:
                ctl.delete(remote_ip, message(RequestType.DELETE, lookup.id_num))
                conn = TalkConnection(sock, peer_label)
                conn.handshake()
                return conn

        # 2. Leave an invitation locally and ring the peer.
        local_id = ctl.transact(local_daemon_ip, message(RequestType.LEAVE_INVITE)).id_num
        announce = ctl.transact(remote_ip, message(RequestType.ANNOUNCE))
        if announce.answer != Answer.SUCCESS:
            ctl.delete(local_daemon_ip, message(RequestType.DELETE, local_id))
            raise TalkError(f"{peer_label}: {ANSWER_TEXT.get(announce.answer, announce.answer.name)}")
        remote_id = announce.id_num
        rings = 1
        if on_ring:
            on_ring(rings)

        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                ctl.delete(local_daemon_ip, message(RequestType.DELETE, local_id))
                ctl.delete(remote_ip, message(RequestType.DELETE, remote_id))
                raise TalkError(f"{peer_label} did not answer within {timeout_s:.0f}s")
            listener.settimeout(min(RING_WAIT_S, remaining))
            try:
                sock, _ = listener.accept()
                break
            except socket.timeout:
                # Refresh our invitation and ring again with a newer id so
                # the remote daemon re-announces.
                local_id = ctl.transact(local_daemon_ip, message(RequestType.LEAVE_INVITE, local_id)).id_num
                reannounce = ctl.transact(remote_ip, message(RequestType.ANNOUNCE, remote_id + 1))
                if reannounce.answer != Answer.SUCCESS:
                    ctl.delete(local_daemon_ip, message(RequestType.DELETE, local_id))
                    raise TalkError(
                        f"{peer_label}: {ANSWER_TEXT.get(reannounce.answer, reannounce.answer.name)}"
                    )
                remote_id = reannounce.id_num
                rings += 1
                if on_ring:
                    on_ring(rings)

        ctl.delete(local_daemon_ip, message(RequestType.DELETE, local_id))
        ctl.delete(remote_ip, message(RequestType.DELETE, remote_id))
        conn = TalkConnection(sock, peer_label)
        conn.handshake()
        return conn
    finally:
        listener.close()
        ctl.close()
