"""Tests for the Z-Library API client: account parsing, login, quota rotation."""

from unittest.mock import MagicMock

import pytest

from shelfmark.release_sources.zlib import api
from shelfmark.release_sources.zlib.api import (
    ZlibAccount,
    ZlibAuthError,
    ZlibClient,
    ZlibQuotaExceededError,
    ZlibUnavailableError,
    available_accounts,
    is_account_exhausted,
    mark_account_exhausted,
    parse_accounts,
)


def _response(status_code=200, payload=None):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = payload if payload is not None else {}
    return response


@pytest.fixture(autouse=True)
def _isolated_state_path(tmp_path, monkeypatch):
    """Point the exhaustion store at a tmp file and reset the module-level cache."""
    state_file = tmp_path / "zlib_account_state.json"
    monkeypatch.setattr(api, "_state_path", lambda: state_file)
    monkeypatch.setattr(api, "_store", None)
    yield state_file
    monkeypatch.setattr(api, "_store", None)


def test_parse_accounts_skips_incomplete_and_duplicate_rows():
    raw = [
        {"email": "a@example.com", "password": "pw1"},
        {"email": "a@example.com", "password": "pw2"},  # duplicate email, skipped
        {"email": "", "password": "pw3"},  # no email, skipped
        {"email": "b@example.com", "password": ""},  # no password, skipped
        {"email": "b@example.com", "password": "pw4"},
        "not-a-dict",
    ]
    accounts = parse_accounts(raw)
    assert accounts == [
        ZlibAccount(email="a@example.com", password="pw1"),
        ZlibAccount(email="b@example.com", password="pw4"),
    ]


def test_parse_accounts_rejects_non_list():
    assert parse_accounts(None) == []
    assert parse_accounts("a@example.com") == []


def test_mark_and_check_exhaustion_persists_across_store_instances(tmp_path):
    mark_account_exhausted("A@Example.com")
    assert is_account_exhausted("a@example.com") is True  # case-insensitive
    assert is_account_exhausted("other@example.com") is False

    # Simulate a process restart by dropping the cached store.
    api._store = None
    assert is_account_exhausted("a@example.com") is True


def test_available_accounts_filters_exhausted():
    accounts = [
        ZlibAccount(email="a@example.com", password="pw"),
        ZlibAccount(email="b@example.com", password="pw"),
    ]
    mark_account_exhausted("a@example.com")
    assert available_accounts(accounts) == [accounts[1]]


def test_login_success_caches_session_and_parses_quota():
    def post(method, url, **kwargs):
        assert method == "POST"
        assert url == "https://mirror.example/eapi/user/login"
        return _response(
            payload={
                "success": 1,
                "user": {
                    "id": "123",
                    "remix_userkey": "key123",
                    "downloads_today": 2,
                    "downloads_limit": 10,
                },
            }
        )

    session = MagicMock()
    session.request.side_effect = post
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    zlib_session = client.login(account)
    assert zlib_session.user_id == "123"
    assert zlib_session.user_key == "key123"
    assert zlib_session.downloads_left == 8

    # Logging in again reuses the cached session instead of calling the API again.
    client.login(account)
    assert session.request.call_count == 1


def test_login_with_no_quota_left_marks_exhausted_and_raises():
    session = MagicMock()
    session.request.return_value = _response(
        payload={
            "success": 1,
            "user": {
                "id": "123",
                "remix_userkey": "key123",
                "downloads_today": 10,
                "downloads_limit": 10,
            },
        }
    )
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    with pytest.raises(ZlibQuotaExceededError):
        client.login(account)

    assert is_account_exhausted("a@example.com") is True


def test_login_failure_raises_auth_error_without_marking_exhausted():
    session = MagicMock()
    session.request.return_value = _response(
        payload={"success": 0, "error": "Wrong email or password"}
    )
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="bad")

    with pytest.raises(ZlibAuthError):
        client.login(account)
    assert is_account_exhausted("a@example.com") is False


def test_every_mirror_down_raises_unavailable():
    session = MagicMock()
    session.request.return_value = _response(status_code=403)
    client = ZlibClient(["https://a.example", "https://b.example"], session=session)

    with pytest.raises(ZlibUnavailableError):
        client.search("dune")
    assert session.request.call_count == 2


def test_search_falls_through_dead_mirror_to_working_one():
    calls = []

    def post(method, url, **kwargs):
        calls.append(url)
        if "a.example" in url:
            return _response(status_code=429)
        return _response(
            payload={
                "success": 1,
                "books": [
                    {
                        "id": "1",
                        "hash": "abc",
                        "title": "Dune",
                        "authors": "Frank Herbert",
                        "extension": "EPUB",
                        "year": "1965",
                    },
                    {"id": "", "hash": "", "title": "Missing ids"},
                ],
            }
        )

    session = MagicMock()
    session.request.side_effect = post
    client = ZlibClient(["https://a.example", "https://b.example"], session=session)
    books = client.search("dune")

    assert len(books) == 1
    assert books[0].title == "Dune"
    assert books[0].authors == ["Frank Herbert"]
    assert books[0].extension == "epub"
    assert any("b.example" in url for url in calls)


def test_download_link_rotates_on_quota_exceeded(monkeypatch):
    """download_link marks the account exhausted on an allowDownload: false response."""

    def post(method, url, **kwargs):
        if url.endswith("/eapi/user/login"):
            return _response(
                payload={
                    "success": 1,
                    "user": {
                        "id": "1",
                        "remix_userkey": "key",
                        "downloads_today": 0,
                        "downloads_limit": 10,
                    },
                }
            )
        return _response(
            payload={
                "file": {
                    "allowDownload": False,
                    "disallowDownloadMessage": "Daily limit reached",
                }
            }
        )

    session = MagicMock()
    session.request.side_effect = post
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    with pytest.raises(ZlibQuotaExceededError):
        client.download_link(account, "1", "hash")
    assert is_account_exhausted("a@example.com") is True


def test_download_link_returns_absolute_url():
    def post(method, url, **kwargs):
        if url.endswith("/eapi/user/login"):
            return _response(
                payload={
                    "success": 1,
                    "user": {"id": "1", "remix_userkey": "key"},
                }
            )
        return _response(payload={"file": {"downloadLink": "/dl/abc123"}})

    session = MagicMock()
    session.request.side_effect = post
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    url, base_url = client.download_link(account, "1", "hash")
    assert url == "https://mirror.example/dl/abc123"
    assert base_url == "https://mirror.example"
