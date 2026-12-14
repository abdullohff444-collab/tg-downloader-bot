"""Validation and formatting tests (no network)."""

from __future__ import annotations

import socket

import pytest

from utils.validators import (
    ValidationError,
    extract_url,
    human_size,
    parse_timestamp,
    safe_filename,
    validate_public_url,
)


def test_extract_url() -> None:
    assert extract_url("смотри https://example.com/a?b=1.") == "https://example.com/a?b=1"
    assert extract_url("нет ссылки") is None


def test_safe_filename() -> None:
    assert safe_filename('a<b>:c?.mp4') == "a_b_c_.mp4"
    assert safe_filename("") == "file"
    assert len(safe_filename("x" * 200)) <= 90


def test_human_size() -> None:
    assert human_size(512) == "512 Б"
    assert human_size(2048) == "2.0 КБ"
    assert human_size(3 * 1024 * 1024) == "3.0 МБ"


def test_parse_timestamp() -> None:
    assert parse_timestamp("12") == 12
    assert parse_timestamp("1:05") == 65
    assert parse_timestamp("01:02:03") == 3723
    assert parse_timestamp("1,5") == 1.5
    with pytest.raises(ValidationError):
        parse_timestamp("abc")


def test_url_rejects_private(monkeypatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    )
    with pytest.raises(ValidationError):
        validate_public_url("http://localhost/admin")
    with pytest.raises(ValidationError):
        validate_public_url("file:///etc/passwd")
    with pytest.raises(ValidationError):
        validate_public_url("http://user:pass@example.com/")


def test_url_accepts_public(monkeypatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    assert validate_public_url("https://example.com/page") == "https://example.com/page"
