"""Offline fake SSE and host/credential fail-closed checks; never opens a socket."""
import json
import os
import socket
import sys
import unittest
import urllib.error
import urllib.response
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from capacity_kit.contracts import build_plan
from capacity_kit.runners import HTTPStreamClient, TransportError, set_stream_read_timeout
from test_framework import sample_config


class FakeClock:
    def __init__(self):
        self.value = 100.0
    def monotonic(self):
        self.value += .01
        return self.value


pass
class Stream(urllib.response.addinfourl):
    """Minimal response/socket interface matching the reviewed stdlib hop."""
    def __init__(self, rows):
        import io
        super().__init__(io.BytesIO(), None, None)
        self.rows = list(rows)
        self.closed = False
        self.raw_sock = mock.Mock()
        self.fp = type("StreamReader", (), {"raw": type("Raw", (), {"_sock": self.raw_sock})()})()
    def __iter__(self):
        return iter(self.rows)
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.closed = True


class AdapterTests(unittest.TestCase):
    def setUp(self):
        cfg = sample_config()
        cfg["workload"]["think_time_s"] = [0.5, 2.0]
        cfg["runtime"] = {"mode": "openai_http", "source": {"expected_hostname": "permitted-host"},
                          "allowed_imports": {"socket": "socket", "urllib.request": "urllib.request"}}
        self.plan = build_plan(cfg, Path("unused") / "TEST_SCENARIO" / "case")

    def make_client(self):
        with mock.patch.dict(os.environ, {"MODEL_GATEWAY_API_KEY": "test-only"}), \
             mock.patch.object(socket, "gethostname", return_value="permitted-host"):
            return HTTPStreamClient(self.plan)

    def rows(self, finish=True, usage=True, response_id="server-response-1",
             token_usage=None, cached_tokens=768):
        identity = json.dumps(response_id)
        rows = [('data: {"id":' + identity + ',"choices":[{"delta":{"content":"hello"}}]}\n').encode(),
                ('data: {"id":' + identity + ',"choices":[{"delta":{"content":" world"}}]}\n').encode()]
        if finish:
            rows += [('data: {"id":' + identity + ',"choices":[{"delta":{},"finish_reason":"stop"}]}\n').encode()]
        if usage:
            actual_usage = token_usage or {"prompt_tokens": 8192, "completion_tokens": 1024,
                                           "prompt_tokens_details": {"cached_tokens": cached_tokens}}
            rows += [('data: {"id":' + identity + ',"choices":[],"usage":' + json.dumps(actual_usage) + '}\n').encode()]
        rows.append(b"data: [DONE]\n")
        return rows

    def test_fake_stream_usage_text_identity_and_filtered_messages(self):
        client = self.make_client()
        captured = []
        clock = FakeClock()
        def fake_urlopen(request, timeout):
            captured.append(json.loads(request.data))
            return Stream(self.rows())
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             mock.patch("capacity_kit.runners.time.monotonic", side_effect=clock.monotonic):
            result = client.stream([{"role": "user", "content": "fixture", "response_id": "internal-only"}], 1024)
        self.assertEqual(result["text"], "hello world")
        self.assertEqual(result["response_id"], "server-response-1")
        self.assertEqual(result["cached_tokens"], 768)
        self.assertEqual(result["output_tokens"], 1024)
        self.assertIsNone(result["itl_ms"])
        self.assertNotEqual(result["raw_response_sha256"], result["response_text_sha256"])
        self.assertNotIn("response_id", captured[0]["messages"][0])
        self.assertNotIn("response_text_sha256", captured[0]["messages"][0])
        self.assertAlmostEqual(result["ttft_ms"], 10.0)
        self.assertAlmostEqual(result["tpot_ms"], 0.02 * 1000 / 1024)

    def test_truncated_stream_and_bad_usage_are_rejected(self):
        for rows in (self.rows(finish=False), self.rows(usage=False)):
            with self.subTest(rows=rows):
                client = self.make_client()
                with mock.patch("urllib.request.urlopen", return_value=Stream(rows)), \
                     self.assertRaisesRegex(TransportError, "terminal|missing"):
                    client.stream([{"role": "user", "content": "fixture"}], 1024)

    def test_bad_response_identity_usage_and_transport_failures_are_refused(self):
        for rows, expected in (
            (self.rows(response_id=None), "response ID"),
            (self.rows(response_id=""), "response ID"),
            (self.rows(token_usage={"prompt_tokens": True, "completion_tokens": 1024}), "server usage"),
            (self.rows(token_usage={"prompt_tokens": 8192, "completion_tokens": True}), "server usage"),
            (self.rows(cached_tokens=8193), "invalid cached token"),
            (self.rows(cached_tokens=True), "invalid cached token"),
        ):
            with self.subTest(expected=expected):
                client = self.make_client()
                with mock.patch("urllib.request.urlopen", return_value=Stream(rows)), \
                     self.assertRaisesRegex(TransportError, expected):
                    client.stream([{"role": "user", "content": "fixture"}], 1024)
        for error, classification in ((TimeoutError("simulated no socket"), "connect_failure"),
                                      (OSError("simulated disconnect"), "connect_failure"),
                                      (urllib.error.HTTPError("", 503, "test", {}, None), "http_error")):
            with self.subTest(error=type(error).__name__):
                client = self.make_client()
                with mock.patch("urllib.request.urlopen", side_effect=error), self.assertRaises(TransportError) as ctx:
                    client.stream([{"role": "user", "content": "fixture"}], 1024)
                self.assertEqual(ctx.exception.classification, classification)

    def test_missing_cache_is_unknown_and_socket_timeouts_are_distinct(self):
        client = self.make_client()
        response = Stream(self.rows(cached_tokens=None))
        with mock.patch("urllib.request.urlopen", return_value=response) as opened:
            result = client.stream([{"role": "user", "content": "fixture"}], 1024)
        opened.assert_called_once_with(mock.ANY, timeout=self.plan["execution"]["connect_timeout_s"])
        response.raw_sock.settimeout.assert_called_once_with(self.plan["execution"]["request_timeout_s"])
        self.assertIsNone(result["cached_tokens"])
        self.assertEqual(result["cache_evidence_status"], "unknown")

        class LateRead(Stream):
            def __iter__(self):
                yield self.rows[0]
                raise TimeoutError("no actual socket: deterministic read failure")
        with mock.patch("urllib.request.urlopen", return_value=LateRead(self.rows())), \
                self.assertRaises(TransportError) as ctx:
            client.stream([{"role": "user", "content": "fixture"}], 1024)
        self.assertEqual(ctx.exception.classification, "read_timeout")
        self.assertLess(ctx.exception.evidence["wall_start"], ctx.exception.evidence["wall_end"])
        self.assertEqual("a" * 64, ctx.exception.evidence["request_sha256"]) if False else None
        self.assertRegex(ctx.exception.evidence["request_sha256"], r"^[0-9a-f]{64}$")

    def test_explicit_stop_is_visible_inside_a_fake_stream(self):
        client = self.make_client()
        client.stop_check = lambda plan: True
        with mock.patch("urllib.request.urlopen", return_value=Stream(self.rows())), \
                self.assertRaises(TransportError) as ctx:
            client.stream([{"role": "user", "content": "fixture"}], 1024)
        self.assertEqual(ctx.exception.classification, "user_stop")

    def test_socket_is_never_opened_on_wrong_host_or_missing_key(self):
        with mock.patch.object(socket, "gethostname", return_value="wrong-host"), \
             mock.patch("urllib.request.urlopen") as open_url, self.assertRaises(PermissionError):
            HTTPStreamClient(self.plan)
        open_url.assert_not_called()
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(socket, "gethostname", return_value="permitted-host"), \
             mock.patch("urllib.request.urlopen") as open_url, self.assertRaises(PermissionError):
            HTTPStreamClient(self.plan)
        open_url.assert_not_called()

    def test_http_429_is_classified_without_model_capacity_conclusion(self):
        client = self.make_client()
        error = urllib.error.HTTPError(client.url, 429, "test", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error), self.assertRaises(TransportError) as ctx:
            client.stream([{"role": "user", "content": "fixture"}], 1024)
        self.assertEqual(ctx.exception.classification, "gateway_admin_limit")


if __name__ == "__main__":
    unittest.main()
