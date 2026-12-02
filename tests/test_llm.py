import unittest

import requests

from ntalkbot.llm import LLMError, OpenAIChatClient


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = str(body)

    def json(self):
        return self._body


def ok(text):
    return FakeResponse(200, {"choices": [{"message": {"content": text}}]})


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.payloads = []

    def post(self, url, headers, json, timeout):
        self.payloads.append(json)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client(session, **kw):
    return OpenAIChatClient(system_prompt="sys", api_key="k", session=session, sleep=lambda s: None, **kw)


class LLMTests(unittest.TestCase):
    def test_send_message_records_history(self):
        session = FakeSession(ok(" hi there "), ok("again"))
        c = client(session, model="m1")
        self.assertEqual(c.send_message("hello"), "hi there")
        c.send_message("more")
        last = session.payloads[-1]
        self.assertEqual(last["model"], "m1")
        self.assertEqual(
            [m["role"] for m in last["messages"]], ["system", "user", "assistant", "user"]
        )

    def test_retries_server_errors_and_network(self):
        session = FakeSession(
            FakeResponse(500), requests.ConnectionError("down"), FakeResponse(429, headers={"Retry-After": "1"}), ok("x")
        )
        self.assertEqual(client(session).send_message("q"), "x")
        self.assertEqual(len(session.payloads), 4)

    def test_client_errors_are_not_retried(self):
        session = FakeSession(FakeResponse(401, {"error": {"message": "bad key"}}))
        c = client(session)
        with self.assertRaisesRegex(LLMError, "401.*bad key"):
            c.send_message("q")
        self.assertEqual(len(session.payloads), 1)
        self.assertEqual(c.history, [])  # unanswered message dropped

    def test_gives_up_after_max_retries(self):
        session = FakeSession(*[FakeResponse(503)] * 3)
        with self.assertRaises(LLMError):
            client(session, max_retries=3).send_message("q")

    def test_history_trimmed_in_pairs(self):
        session = FakeSession(*[ok(str(i)) for i in range(5)])
        c = client(session, max_history_messages=4)
        for i in range(5):
            c.send_message(f"u{i}")
        self.assertEqual(len(c.history), 4)
        self.assertEqual(c.history[0], {"role": "user", "content": "u3"})

    def test_requires_key_and_prompt(self):
        import os

        saved = os.environ.pop("OPENAI_API_KEY", None)
        try:
            with self.assertRaises(ValueError):
                OpenAIChatClient(system_prompt="sys")
            with self.assertRaises(ValueError):
                OpenAIChatClient(system_prompt=" ", api_key="k")
        finally:
            if saved is not None:
                os.environ["OPENAI_API_KEY"] = saved
