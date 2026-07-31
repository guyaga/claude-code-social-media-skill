from __future__ import annotations

import importlib.util
import io
import json
import unittest
from contextlib import redirect_stderr
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "xquik_context.py"
SPEC = importlib.util.spec_from_file_location("xquik_context", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Unable to load xquik_context.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FakeResponse:
    def __init__(
        self,
        payload: object,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.body = json.dumps(payload).encode()
        self.headers = headers or {}
        self.closed = False

    def read(self, amount: int = -1) -> bytes:
        return self.body[:amount]

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    def __init__(
        self,
        response: FakeResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.requests: list[tuple[Request, float]] = []

    def open(self, request: Request, timeout: float) -> FakeResponse:
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        if self.response is None:
            raise AssertionError("Fake response is required")
        return self.response


class XquikContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = {
            "tweet": {
                "id": "1234567890123456789",
                "text": "Launch update",
                "createdAt": "2026-07-30T12:00:00Z",
                "likeCount": 5,
                "retweetCount": 3,
                "replyCount": 2,
                "quoteCount": 1,
                "viewCount": 100,
                "secretField": "drop me",
            },
            "author": {
                "id": "42",
                "username": "builder",
                "name": "Builder",
                "verified": True,
                "privateField": "drop me",
            },
        }

    def test_extracts_id_from_supported_inputs(self) -> None:
        self.assertEqual(
            MODULE.extract_tweet_id("123456789012345"),
            "123456789012345",
        )
        self.assertEqual(
            MODULE.extract_tweet_id("https://x.com/builder/status/1234567890123456789"),
            "1234567890123456789",
        )

    def test_rejects_unsafe_or_ambiguous_urls(self) -> None:
        invalid_values = (
            "http://x.com/user/status/123456789012345",
            "https://x.com@evil.example/user/status/123456789012345",
            "https://x.com/user/status/123456789012345?redirect=1",
            "https://example.com/user/status/123456789012345",
            "https://x.com/user/not-status/123456789012345",
        )
        for value in invalid_values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                MODULE.extract_tweet_id(value)

    def test_requires_approval_before_key_or_network_access(self) -> None:
        opener = FakeOpener(FakeResponse(self.payload))
        with self.assertRaises(PermissionError):
            MODULE.fetch_context(
                "123456789012345",
                approved_paid_read=False,
                environ={},
                opener=opener,
            )
        self.assertEqual(opener.requests, [])

    def test_requires_environment_key_without_reading_files(self) -> None:
        opener = FakeOpener(FakeResponse(self.payload))
        with self.assertRaisesRegex(RuntimeError, "XQUIK_API_KEY is missing"):
            MODULE.fetch_context(
                "123456789012345",
                approved_paid_read=True,
                environ={},
                opener=opener,
            )
        self.assertEqual(opener.requests, [])

    def test_uses_fixed_read_only_endpoint_and_reduces_output(self) -> None:
        response = FakeResponse(self.payload)
        opener = FakeOpener(response)
        result = MODULE.fetch_context(
            "https://twitter.com/builder/status/1234567890123456789",
            approved_paid_read=True,
            environ={"XQUIK_API_KEY": "xq_test"},
            opener=opener,
        )
        self.assertEqual(len(opener.requests), 1)
        request, timeout = opener.requests[0]
        self.assertEqual(
            request.full_url,
            "https://xquik.com/api/v1/x/tweets/1234567890123456789",
        )
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.get_header("X-api-key"), "xq_test")
        self.assertEqual(timeout, 30)
        self.assertTrue(response.closed)
        self.assertEqual(
            result,
            {
                "post": {
                    "id": "1234567890123456789",
                    "url": "https://x.com/i/status/1234567890123456789",
                    "text": "Launch update",
                    "createdAt": "2026-07-30T12:00:00Z",
                    "metrics": {
                        "likes": 5,
                        "reposts": 3,
                        "replies": 2,
                        "quotes": 1,
                        "views": 100,
                    },
                },
                "author": {
                    "id": "42",
                    "username": "builder",
                    "name": "Builder",
                    "verified": True,
                },
                "untrustedContent": True,
            },
        )

    def test_supports_snake_case_contract_fields(self) -> None:
        payload = {
            "tweet": {
                "id": "123456789012345",
                "text": "Update",
                "created_at": 1_785_388_800,
                "like_count": 1,
                "retweet_count": 2,
                "reply_count": 3,
                "quote_count": 4,
                "view_count": 5,
            }
        }
        result = MODULE.reduced_context(payload)
        self.assertEqual(result["post"]["createdAt"], 1_785_388_800)
        self.assertEqual(result["post"]["metrics"]["reposts"], 2)

    def test_rejects_oversized_response_from_header(self) -> None:
        response = FakeResponse(
            self.payload,
            headers={"Content-Length": "1000001"},
        )
        with self.assertRaisesRegex(RuntimeError, "too large"):
            MODULE.read_json(response)

    def test_rejects_oversized_response_body(self) -> None:
        response = FakeResponse(self.payload)
        response.body = b"{" + b" " * MODULE.MAX_RESPONSE_BYTES + b"}"
        with self.assertRaisesRegex(RuntimeError, "too large"):
            MODULE.read_json(response)

    def test_rejects_invalid_response_shapes(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "invalid response"):
            MODULE.read_json(FakeResponse(["not", "an", "object"]))
        with self.assertRaisesRegex(RuntimeError, "missing the post"):
            MODULE.reduced_context({})
        with self.assertRaisesRegex(RuntimeError, "required post fields"):
            MODULE.reduced_context({"tweet": {"id": "123"}})
        with self.assertRaisesRegex(RuntimeError, "required post fields"):
            MODULE.reduced_context(
                {
                    "tweet": {
                        "id": "123456789012345<script>",
                        "text": "unsafe ID",
                    }
                }
            )

    def test_drops_nested_or_invalid_scalar_fields(self) -> None:
        payload = {
            "tweet": {
                "id": "123456789012345",
                "text": "Update",
                "createdAt": {"nested": "value"},
                "likeCount": float("inf"),
                "viewCount": True,
                "replyCount": -1,
            },
            "author": {
                "id": {"nested": "value"},
                "username": ["builder"],
                "name": "A" * 250,
                "verified": "yes",
            },
        }
        result = MODULE.reduced_context(payload)
        self.assertIsNone(result["post"]["createdAt"])
        self.assertIsNone(result["post"]["metrics"]["likes"])
        self.assertIsNone(result["post"]["metrics"]["replies"])
        self.assertIsNone(result["post"]["metrics"]["views"])
        self.assertIsNone(result["author"]["id"])
        self.assertIsNone(result["author"]["username"])
        self.assertEqual(result["author"]["name"], "A" * 200)
        self.assertIsNone(result["author"]["verified"])

    def test_maps_http_errors_without_exposing_response_body(self) -> None:
        for code, message in (
            (401, "authentication failed"),
            (402, "credit is required"),
            (404, "not found"),
            (429, "rate limit"),
            (500, "request failed"),
        ):
            error = HTTPError(
                "https://xquik.com/private",
                code,
                "sensitive upstream detail",
                Message(),
                None,
            )
            with (
                self.subTest(code=code),
                self.assertRaisesRegex(RuntimeError, message),
            ):
                MODULE.fetch_context(
                    "123456789012345",
                    approved_paid_read=True,
                    environ={"XQUIK_API_KEY": "xq_test"},
                    opener=FakeOpener(error=error),
                )

    def test_main_reports_errors_without_traceback(self) -> None:
        error_output = io.StringIO()
        with redirect_stderr(error_output):
            result = MODULE.main(["123456789012345"])
        self.assertEqual(result, 1)
        self.assertEqual(
            error_output.getvalue(),
            "Approve one paid Xquik read before continuing.\n",
        )


if __name__ == "__main__":
    unittest.main()
