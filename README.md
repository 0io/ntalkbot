# ntalkbot

An LLM chatbot you can `talk(1)` to.

ntalkbot speaks the BSD 4.3+ **ntalk** protocol natively: the UDP control
protocol (port 518) used to rendezvous through talk daemons, and the TCP
character stream of the conversation itself. It does not drive the `talk`
program or scrape its curses screen, so it sees exactly what the other person
types (including their backspaces) and nothing else.

```
 [Connection established]
 hey bot, what does finger(1) do?
------------------------------------------------------------------------
Hi! finger shows who is logged in on a host and, for a given user, their
real name, terminal, idle time and .plan file. A lovely relic of the
friendlier internet.
```

## Requirements

- Python 3.11+
- An OpenAI API key (or any OpenAI-compatible endpoint via `base_url`)
- A talk client for the humans: `sudo apt install talk` (netkit `ntalk`)

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
cp examples/config.toml examples/system.txt .   # then edit
export OPENAI_API_KEY=sk-...                     # or set openai_api_key
```

## Two ways to talk to it

### 1. Serve mode: people call the bot

```bash
ntalkbot serve
# then, from any host on an allowed network:
talk ntalkbot@thishost
```

`serve` makes ntalkbot **the host's talk daemon**. It keeps the normal
invitation table (so `LEAVE_INVITE` / `LOOK_UP` / `DELETE` work as with
`in.ntalkd`), and when an `ANNOUNCE` arrives for the bot's name it connects
straight back to the caller and starts chatting. Several callers can chat at
once (`max_sessions`), each with their own conversation history.

Why replace talkd instead of sitting behind it? A real talkd delivers
"talk request from ..." banners to a user's terminal by looking them up in
utmp. A bot has no terminal, and some current systems no longer maintain
`/run/utmp` at all (logins are tracked by systemd-logind instead), in which
case `in.ntalkd` cannot find anyone.

Notes:

- Port 518 needs root or `CAP_NET_BIND_SERVICE`, and must not already be held
  by inetd's `in.ntalkd`. See `contrib/ntalkbot.service` for a hardened
  systemd unit and the inetd change. Without root you can try it on another
  port (`--port 5518`), but stock talk clients always use 518.
- ANNOUNCEs for any other user are answered `NOT_HERE` (this daemon does not
  write to terminals).
- Only callers from `allow_from` networks are answered (default: loopback,
  private ranges, Tailscale's 100.64.0.0/10). A caller's rendezvous address
  must match the datagram's source, so the daemon can't be used to make
  connections to third-party hosts.

### 2. Call mode: the bot calls a person

```bash
ntalkbot call alice@otherhost        # also: alice, otherhost!alice, alice@host pts/3
```

This works like `talk alice@otherhost`. If Alice has already invited the bot
(she ran `talk ntalkbot@thishost`), the bot connects to her immediately.
Otherwise it leaves an invitation with the local talk daemon
(`local_daemon_host`) and asks Alice's talk daemon to announce it on her
terminal, ringing again every 30 seconds until she answers or
`call_timeout_seconds` passes. The process exits when the conversation ends.

The local daemon can be `in.ntalkd` or a running `ntalkbot serve`. Alice's
host needs a working talkd that can find her in utmp.

## How a conversation flows

- Keystrokes are collected as they arrive, with the peer's erase, kill-line
  and word-erase characters applied (as negotiated in the talk handshake).
- Once they press Enter and pause for `flush_interval_seconds`, everything
  typed since the last reply goes to the LLM in one message. An unfinished
  line is sent after `partial_line_timeout_seconds`.
- The reply is converted to plain ASCII, word-wrapped to `line_width`, and
  "typed" at `typing_speed_chars_per_sec`.
- If `initial_user_prompt` is set, it is sent to the LLM when a session
  opens, so the bot greets first.
- The session ends when the peer quits, or after `idle_timeout_seconds`
  without activity. An LLM failure produces a short apology instead of
  ending the session.

## Configuration

All keys are optional; see [`examples/config.toml`](examples/config.toml) for
every option and its default. `./config.toml` is read if present, or pass
`--config PATH` (which must exist). Relative `system_prompt_file` paths are
resolved against the config file's directory.

CLI options override the file:

```
ntalkbot [--config PATH] [--system-prompt TEXT | --system-prompt-file PATH]
         [--initial-user-prompt TEXT] [--model NAME] [--name BOTNAME]
         [--port N] [-v] {call PEER [TTY] | serve [--bind ADDR]}
```

Each session's system prompt is your prompt plus a short note telling the
model it is on a plain-ASCII, ~72-column talk screen with `user@host`.

## Troubleshooting

- **`talk` hangs at "Checking for invitation on caller's machine"** on a
  Debian/Ubuntu host when calling a local user without `@host`: the hostname
  resolves to 127.0.1.1, talkd replies from 127.0.0.1, and talk discards the
  reply. Use `talk ntalkbot@localhost` (or the LAN name) instead.
- **`cannot bind UDP port 518`**: run with `CAP_NET_BIND_SERVICE`, and disable
  the `ntalk`/`talk` lines in `/etc/inetd.conf`.
- **"your party is not logged on"** in call mode: the remote talkd couldn't
  find the user in utmp (not logged in, or a distro without utmp).
- **"your party is refusing messages"**: the caller's IP is not in
  `allow_from`, or the remote user has `mesg n`.
- **The bot apologises instead of answering**: run with `-v`; the log shows
  the HTTP error (e.g. a bad API key, which is not retried).

## Development

```bash
python3 -m unittest discover -s tests -t . -v
```

The integration tests run a real UDP daemon and real TCP talk sessions on
loopback with a fake LLM, and need no network or API key.

Protocol layout and the module map:

| module | role |
| --- | --- |
| `protocol.py` | `CTL_MSG` / `CTL_RESPONSE` packing (84/24 bytes, network order) |
| `client.py` | control-protocol client; `call()` rendezvous like talk(1) |
| `daemon.py` | talkd replacement with invitation table; answers bot calls |
| `connection.py` | TCP stream, edit-char handshake, keystroke editing |
| `conversation.py` | batching input, LLM turn-taking, typing replies |
| `llm.py` | OpenAI chat-completions client with history and retries |
| `bot.py` | wiring for call and serve modes |
