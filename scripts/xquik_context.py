#!/usr/bin/env python3
"""Read one X post through Xquik after explicit paid-read approval."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections.abc import Mapping
from http.client import HTTPMessage
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)

API_ORIGIN = "https://xquik.com"
API_PATH = "/api/v1/x/tweets/"
MAX_RESPONSE_BYTES = 1_000_000
MAX_TEXT_LENGTH = 20_000
TWEET_ID_PATTERN = re.compile(r"^\d{15,20}$")
ALLOWED_X_HOSTS = frozenset(
    {
        "mobile.twitter.com",
        "twitter.com",
        "www.twitter.com",
        "x.com",
        "www.x.com",
    }
)


class Response(Protocol):
    """Minimal response interface used by the reader."""

    headers: Mapping[str, str]

    def read(self, amount: int = -1) -> bytes: ...

    def close(self) -> None: ...


class Opener(Protocol):
    """Minimal URL opener interface used by the reader."""

    def open(self, request: Request, timeout: float) -> Response: ...


class XquikResponseError(RuntimeError):
    """The Xquik response could not satisfy the public contract."""


class NoRedirectHandler(HTTPRedirectHandler):
    """Reject redirects so credentials stay on the fixed Xquik origin."""

    def redirect_request(
        self,
        request: Request,
        file_pointer: object,
        code: int,
        message: str,
        headers: HTTPMessage,
        new_url: str,
    ) -> None:
        del request, file_pointer, code, message, headers, new_url


def extract_tweet_id(value: str) -> str:
    """Return a validated numeric post ID."""
    candidate = value.strip()
    if TWEET_ID_PATTERN.fullmatch(candidate):
        return candidate

    parsed = urlsplit(candidate)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_X_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use a numeric post ID or an HTTPS X status URL.")

    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) != 3 or segments[1] != "status":
        raise ValueError("Use a numeric post ID or an HTTPS X status URL.")

    tweet_id = segments[2]
    if not TWEET_ID_PATTERN.fullmatch(tweet_id):
        raise ValueError("X status URLs must contain a 15-20 digit post ID.")
    return tweet_id


def require_api_key(environ: Mapping[str, str]) -> str:
    """Return the configured Xquik key without inspecting secret files."""
    api_key = environ.get("XQUIK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "XQUIK_API_KEY is missing. Export it before requesting X context."
        )
    return api_key


def read_json(response: Response) -> Mapping[str, Any]:
    """Read a bounded JSON object from the API response."""
    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_RESPONSE_BYTES:
                raise XquikResponseError("Xquik response is too large.")
        except ValueError:
            pass

    payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise XquikResponseError("Xquik response is too large.")
    try:
        parsed = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise XquikResponseError("Xquik returned an invalid response.") from error
    if not isinstance(parsed, dict):
        raise XquikResponseError("Xquik returned an invalid response.")
    return parsed


def reduced_context(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return only the fields needed to draft social content."""
    tweet = payload.get("tweet")
    author = payload.get("author")
    if not isinstance(tweet, dict):
        raise XquikResponseError("Xquik response is missing the post.")
    if author is not None and not isinstance(author, dict):
        raise XquikResponseError("Xquik returned an invalid author.")

    tweet_id = string_field(tweet, "id")
    text = string_field(tweet, "text")[:MAX_TEXT_LENGTH]
    if not TWEET_ID_PATTERN.fullmatch(tweet_id) or not text:
        raise XquikResponseError("Xquik response is missing required post fields.")

    return {
        "post": {
            "id": tweet_id,
            "url": f"https://x.com/i/status/{tweet_id}",
            "text": text,
            "createdAt": first_scalar_field(
                tweet,
                "createdAt",
                "created_at",
            ),
            "metrics": {
                "likes": first_number_field(tweet, "likeCount", "like_count"),
                "reposts": first_number_field(
                    tweet,
                    "retweetCount",
                    "retweet_count",
                ),
                "replies": first_number_field(
                    tweet,
                    "replyCount",
                    "reply_count",
                ),
                "quotes": first_number_field(
                    tweet,
                    "quoteCount",
                    "quote_count",
                ),
                "views": first_number_field(tweet, "viewCount", "view_count"),
            },
        },
        "author": reduce_author(author),
        "untrustedContent": True,
    }


def string_field(record: Mapping[str, Any], key: str) -> str:
    """Return one string field or an empty string."""
    value = record.get(key)
    return value if isinstance(value, str) else ""


def first_scalar_field(record: Mapping[str, Any], *keys: str) -> Any:
    """Return the first safe scalar field from a response record."""
    for key in keys:
        value = record.get(key)
        if isinstance(value, str):
            return value[:200]
        number = safe_number(value)
        if number is not None:
            return number
    return None


def first_number_field(record: Mapping[str, Any], *keys: str) -> int | float | None:
    """Return the first nonnegative numeric field."""
    for key in keys:
        value = safe_number(record.get(key))
        if value is not None and value >= 0:
            return value
    return None


def reduce_author(author: object) -> dict[str, Any] | None:
    """Return public author fields used for attribution."""
    if not isinstance(author, dict):
        return None
    return {
        "id": bounded_string(author.get("id"), 100),
        "username": bounded_string(author.get("username"), 100),
        "name": bounded_string(author.get("name"), 200),
        "verified": (
            author.get("verified") if isinstance(author.get("verified"), bool) else None
        ),
    }


def bounded_string(value: object, limit: int) -> str | None:
    """Return a bounded string value."""
    return value[:limit] if isinstance(value, str) else None


def safe_number(value: object) -> int | float | None:
    """Return a finite non-boolean number."""
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (not isinstance(value, float) or math.isfinite(value))
    ):
        return value
    return None


def fetch_context(
    value: str,
    *,
    approved_paid_read: bool,
    environ: Mapping[str, str] = os.environ,
    opener: Opener | None = None,
) -> dict[str, Any]:
    """Fetch one reduced post context after explicit approval."""
    if not approved_paid_read:
        raise PermissionError("Approve one paid Xquik read before continuing.")

    tweet_id = extract_tweet_id(value)
    api_key = require_api_key(environ)
    request = Request(
        f"{API_ORIGIN}{API_PATH}{tweet_id}",
        headers={
            "Accept": "application/json",
            "User-Agent": "claude-code-social-media-skill/1",
            "x-api-key": api_key,
        },
        method="GET",
    )
    active_opener = opener or build_opener(NoRedirectHandler())

    try:
        response = active_opener.open(request, timeout=30)
        try:
            return reduced_context(read_json(response))
        finally:
            response.close()
    except HTTPError as error:
        if error.code == 401:
            message = "Xquik authentication failed. Check XQUIK_API_KEY."
        elif error.code == 402:
            message = "Xquik credit is required. Ask before any new payment."
        elif error.code == 404:
            message = "X post not found. Check the post ID."
        elif error.code == 429:
            message = "Xquik rate limit reached. Try again later."
        elif 300 <= error.code < 400:
            message = "Xquik redirect blocked."
        else:
            message = "Xquik request failed."
        raise RuntimeError(message) from error
    except URLError as error:
        raise RuntimeError("Xquik request failed.") from error


def parse_args(arguments: list[str]) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Read one X post through Xquik.",
    )
    parser.add_argument("post", help="Numeric post ID or HTTPS X status URL")
    parser.add_argument(
        "--approve-paid-read",
        action="store_true",
        help="Confirm approval for this one paid lookup",
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    """Run the command-line reader."""
    options = parse_args(arguments if arguments is not None else sys.argv[1:])
    try:
        context = fetch_context(
            options.post,
            approved_paid_read=options.approve_paid_read,
        )
    except (PermissionError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(context, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
