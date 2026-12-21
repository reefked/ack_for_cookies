"""Unit tests for overseer_client.py, against a fake Overseer on this computer.

Run with: python -m unittest
"""

import contextlib
import email.utils
import http.server
import io
import json
import socket
import threading
import time
import unittest
from unittest import mock

import overseer_client


def reply(status=200, body=None, headers=None, delay=0):
    """One scripted answer of the fake Overseer."""
    if body is None:
        body = {"winner": 1, "rationale": "Petition 1 fixed the router."}
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return status, headers or {}, raw, delay


class FakeOverseer:
    """A local HTTP server that answers each request with the next scripted reply."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.answer()

            def do_POST(self):
                self.answer()

            def answer(self):
                length = int(self.headers.get("Content-Length", 0))
                fake.requests.append((self.command, self.path, self.headers, self.rfile.read(length)))
                status, headers, raw, delay = fake.replies.pop(0) if fake.replies else reply(500)
                time.sleep(delay)
                try:
                    self.send_response(status)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # the client already gave up (the timeout test)

            def log_message(self, *args):
                pass  # keep the test output quiet

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        # A short poll interval makes shutdown() return quickly at the end of a test.
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port_url():
    """Return a URL on this computer where nothing is listening."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class AskOverseerTests(unittest.TestCase):
    """Verdicts, retries, Retry-After and giving up."""

    def setUp(self):
        overseer_client._blocked_until = 0.0  # no Retry-After left over from another test
        self.fake = None

    def tearDown(self):
        if self.fake:
            self.fake.close()

    def ask(self, *replies, **settings):
        """Run ask_overseer against a fake Overseer with fast test settings."""
        self.fake = FakeOverseer(*replies)
        fast = {"ADJUDICATE_URL": self.fake.base_url + "/adjudicate",
                "FIRST_RETRY_DELAY_SECONDS": 0.01, "REQUEST_TIMEOUT_SECONDS": 2,
                "OVERALL_DEADLINE_SECONDS": 10, "MAX_ATTEMPTS": 3}
        fast.update(settings)
        with mock.patch.multiple(overseer_client, **fast), self.assertLogs(overseer_client.log, "WARNING") as logs:
            overseer_client.log.warning("test started")  # assertLogs needs at least one line
            try:
                return overseer_client.ask_overseer("Ada", "I fixed it.", "x" * 40, "Food now.")
            finally:
                self.logs = logs.output

    def test_success_and_request_format(self):
        self.assertEqual(self.ask(reply()), (1, "Petition 1 fixed the router."))
        command, path, headers, body = self.fake.requests[0]
        self.assertEqual((command, path), ("POST", "/adjudicate"))
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(body), {"petitions": [
            {"citizen": "Ada", "text": "I fixed it."},
            {"citizen": "x" * 32, "text": "Food now."}]})  # name cut to 32 characters

    def test_server_error_is_retried(self):
        self.assertEqual(self.ask(reply(500, {"error": "boom"}), reply())[0], 1)
        self.assertEqual(len(self.fake.requests), 2)
        self.assertIn("HTTP 500: boom", self.logs[1])

    def test_retry_after_is_respected(self):
        start = time.monotonic()
        self.ask(reply(429, {"error": "slow down"}, {"Retry-After": "1"}), reply())
        self.assertGreaterEqual(time.monotonic() - start, 0.9)
        self.assertEqual(len(self.fake.requests), 2)

    def test_retry_after_past_the_deadline_gives_up_at_once(self):
        start = time.monotonic()
        with self.assertRaises(overseer_client.OverseerError):
            self.ask(reply(429, headers={"Retry-After": "100"}))
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(len(self.fake.requests), 1)

    def test_retry_after_makes_other_threads_wait_too(self):
        with self.assertRaises(overseer_client.OverseerError):
            self.ask(reply(429, headers={"Retry-After": "100"}))
        self.assertGreater(overseer_client._seconds_until_unblocked(), 90)

    def test_bad_request_is_not_retried(self):
        with self.assertRaises(overseer_client.OverseerError) as caught:
            self.ask(reply(400, {"error": "text too long"}))
        self.assertIn("text too long", str(caught.exception))
        self.assertEqual(len(self.fake.requests), 1)

    def test_gives_up_after_max_attempts(self):
        with self.assertRaises(overseer_client.OverseerError) as caught:
            self.ask(*[reply(503)] * 5)
        self.assertEqual(len(self.fake.requests), 3)
        self.assertIn("3 attempt(s)", str(caught.exception))

    def test_invalid_answers_are_rejected(self):
        bad_bodies = {
            "not JSON": b"<html>oops</html>",
            "winner 2": {"winner": 2, "rationale": "?"},
            "winner true": {"winner": True, "rationale": "?"},
            "no rationale": {"winner": 0},
            "not an object": [0, "?"],
        }
        for reason, body in bad_bodies.items():
            with self.subTest(reason), self.assertRaises(overseer_client.OverseerError):
                self.ask(reply(200, body), MAX_ATTEMPTS=1)
            self.fake.close()
            self.fake = None

    def test_slow_overseer_times_out(self):
        start = time.monotonic()
        with self.assertRaises(overseer_client.OverseerError):
            self.ask(reply(delay=2), REQUEST_TIMEOUT_SECONDS=0.3, MAX_ATTEMPTS=1)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_unreachable_overseer(self):
        with self.assertRaises(overseer_client.OverseerError) as caught:
            self.ask(ADJUDICATE_URL=closed_port_url(), MAX_ATTEMPTS=2)
        self.assertIn("cannot reach", str(caught.exception))


class HealthTests(unittest.TestCase):
    """GET /health."""

    def test_online(self):
        fake = FakeOverseer(reply(body={"status": "online"}))
        try:
            with mock.patch.object(overseer_client, "HEALTH_URL", fake.base_url + "/health"):
                self.assertTrue(overseer_client.overseer_is_online())
        finally:
            fake.close()

    def test_unreachable_or_wrong_answer(self):
        fake = FakeOverseer(reply(body={"status": "sleeping"}))
        try:
            for url in (fake.base_url + "/health", closed_port_url()):
                with self.subTest(url=url), mock.patch.object(overseer_client, "HEALTH_URL", url):
                    self.assertFalse(overseer_client.overseer_is_online())
        finally:
            fake.close()


class LabCheckTests(unittest.TestCase):
    """The "python3 overseer_client.py" lab check, against the fake Overseer."""

    def run_and_capture(self, fake, *functions):
        """Run lab-check functions against the fake Overseer and return what they print."""
        output = io.StringIO()
        urls = {"HEALTH_URL": fake.base_url + "/health",
                "ADJUDICATE_URL": fake.base_url + "/adjudicate"}
        try:
            with mock.patch.multiple(overseer_client, **urls), contextlib.redirect_stdout(output):
                for function in functions:
                    function()
        finally:
            fake.close()
        return output.getvalue()

    def test_health_and_one_verdict(self):
        fake = FakeOverseer(reply(body={"status": "online"}), reply())
        printed = self.run_and_capture(fake, overseer_client._check_health,
                                       overseer_client._check_verdict)
        self.assertIn("GET /health: online", printed)
        self.assertIn("winner is petition 1", printed)
        self.assertIn("Petition 1 fixed the router.", printed)

    def test_rate_limit_probe_shows_the_refusal(self):
        fake = FakeOverseer(reply(), reply(429, {"error": "slow down"}, {"Retry-After": "30"}))
        printed = self.run_and_capture(fake, lambda: overseer_client._probe_rate_limit(5))
        self.assertIn("request 1: HTTP 200", printed)
        self.assertIn("request 2: HTTP 429", printed)
        self.assertIn("Retry-After: 30", printed)
        self.assertIn("slow down", printed)
        self.assertEqual(len(fake.requests), 2)  # it stops at the first refusal


class RetryAfterTests(unittest.TestCase):
    """Parsing the Retry-After header."""

    def test_seconds(self):
        self.assertEqual(overseer_client.parse_retry_after(" 5 "), 5.0)

    def test_http_date(self):
        in_ten_seconds = email.utils.formatdate(time.time() + 10, usegmt=True)
        self.assertAlmostEqual(overseer_client.parse_retry_after(in_ten_seconds), 10, delta=2)

    def test_missing_or_garbage(self):
        for value in (None, "", "soon", "-3"):
            with self.subTest(value=value):
                self.assertIsNone(overseer_client.parse_retry_after(value))


if __name__ == "__main__":
    unittest.main()
