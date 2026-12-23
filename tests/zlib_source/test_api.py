"""Tests for the Z-Library API client: account parsing, login, quota rotation."""

from unittest.mock import MagicMock

import pytest
import requests

from shelfmark.release_sources.zlib import api
from shelfmark.release_sources.zlib.api import (
    ZlibAccount,
    ZlibAuthError,
    ZlibClient,
    ZlibError,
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


def test_login_with_require_quota_false_returns_session_even_at_zero_downloads():
    session = MagicMock()
    session.request.return_value = _response(
        payload={
            "success": 1,
            "user": {
                "id": "1",
                "remix_userkey": "key",
                "downloads_today": 10,
                "downloads_limit": 10,
            },
        }
    )
    client = ZlibClient(["https://mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    zlib_session = client.login(account, require_quota=False)
    assert zlib_session.downloads_left == 0
    # Still recorded as exhausted for download purposes.
    assert is_account_exhausted("a@example.com") is True

    # A later default (download) login must not silently succeed from the cached session.
    with pytest.raises(ZlibQuotaExceededError):
        client.login(account)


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


def test_every_mirror_down_raises_unavailable(monkeypatch):
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ())
    session = MagicMock()
    session.request.return_value = _response(status_code=403)
    client = ZlibClient(["https://a.example", "https://b.example"], session=session)

    with pytest.raises(ZlibUnavailableError):
        client.search("dune")
    assert session.request.call_count == 2


@pytest.mark.parametrize(
    ("scores", "quality", "interest"),
    [
        ({}, None, None),
        ({"qualityScore": 5, "interestScore": "4.25"}, 5.0, 4.25),
        ({"qualityScore": " 0.1 ", "interestScore": 3.5}, 0.1, 3.5),
        ({"qualityScore": 0, "interestScore": "5.01"}, None, None),
        ({"qualityScore": -1, "interestScore": "5"}, None, 5.0),
        ({"qualityScore": True, "interestScore": False}, None, None),
        ({"qualityScore": "bad", "interestScore": []}, None, None),
        ({"qualityScore": "NaN", "interestScore": float("inf")}, None, None),
        ({"qualityScore": 10**400, "interestScore": "1e400"}, None, None),
    ],
)
def test_book_from_payload_parses_optional_scores(scores, quality, interest):
    book = api._book_from_payload({"id": "123", "hash": "abc", "title": "Dune", **scores})
    assert book is not None
    assert book.quality_score == quality
    assert book.interest_score == interest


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


def test_fallback_mirrors_are_only_tried_after_configured_mirrors(monkeypatch):
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ("https://fallback.example",))
    client = ZlibClient(["https://mirror-one.example", "https://mirror-two.example"])
    assert client._base_urls == [
        "https://mirror-one.example",
        "https://mirror-two.example",
        "https://fallback.example",
    ]


def test_fallback_mirror_already_configured_is_not_duplicated(monkeypatch):
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ("https://mirror-one.example",))
    client = ZlibClient(["https://mirror-one.example"])
    assert client._base_urls == ["https://mirror-one.example"]


def test_falls_back_to_a_known_mirror_when_configured_mirror_is_content_only(monkeypatch):
    """Reproduces the real-world bug: a configured mirror that answers 200 with an
    HTML/JS shell on every path (including /eapi) instead of JSON. The client must
    fall through to a known-working mirror rather than giving up."""
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ("https://fallback.example",))

    def post(method, url, **kwargs):
        if url.startswith("https://content-mirror.example"):
            response = MagicMock()
            response.status_code = 200
            response.json.side_effect = ValueError("not json")
            return response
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

    session = MagicMock()
    session.request.side_effect = post
    client = ZlibClient(["https://content-mirror.example"], session=session)
    account = ZlibAccount(email="a@example.com", password="pw")

    zlib_session = client.login(account)
    assert zlib_session.user_id == "1"
    assert zlib_session.base_url == "https://fallback.example"


def test_no_implicit_login_fallback(monkeypatch):
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ())
    session = MagicMock()
    session.request.return_value = _response()
    session.request.return_value.json.side_effect = ValueError("HTML")
    client = ZlibClient(["https://API.example:443/", "https://api.example"], session=session)
    with pytest.raises(ZlibUnavailableError):
        client.login(ZlibAccount("a@example.com", "pw"))
    session.request.assert_called_once()
    assert session.request.call_args.args[1] == "https://api.example/eapi/user/login"


@pytest.mark.parametrize(
    "base",
    [
        "",
        "http://api.example",
        "api.example",
        "https://",
        "https://user:pw@api.example",
        "https://api.example/path",
        "https://api.example//",
        "https://api.example?",
        "https://api.example#secret",
        "https://api.example:65536",
        "https://api.example:0",
        "https://api.example\\@other.example",
        "https://api.exa\nmple",
        "https://[::1",
        "https://api%2eexample",
        "https://api.example?token=secret",
    ],
)
def test_invalid_origins_never_receive_requests(base, monkeypatch):
    monkeypatch.setattr(api, "_FALLBACK_MIRRORS", ())
    session = MagicMock()
    monkeypatch.setattr(api.requests, "Session", session)
    assert api.check_mirror(base)
    session.assert_not_called()
    with pytest.raises(ZlibUnavailableError):
        ZlibClient([base], session=session).login(ZlibAccount("a@example.com", "pw"))
    session.request.assert_not_called()


@pytest.mark.parametrize("status", [200, 400, 401, 403, 422])
def test_login_rejection_is_terminal(status):
    session = MagicMock()
    session.request.return_value = _response(status, {"success": 0, "error": "Bad password"})
    client = ZlibClient(["https://a.example", "https://b.example"], session=session)
    with pytest.raises(ZlibAuthError):
        client.login(ZlibAccount("a@example.com", "pw"))
    session.request.assert_called_once()


def test_failover_only_between_explicit_origins_with_no_redirects():
    session = MagicMock()
    session.request.side_effect = [
        requests.Timeout(),
        _response(307),
        _response(payload={"success": 1}),
        _response(payload={"success": 1, "user": {"id": "1", "remix_userkey": "key"}}),
        _response(302),
        _response(500),
        _response(payload={"books": {}}),
        _response(payload={"success": 1, "books": []}),
    ]
    origins = [f"https://{letter}.example" for letter in "abcd"]
    client = ZlibClient(origins, session=session)
    auth = client.login(ZlibAccount("a@example.com", "pw"))
    assert auth.base_url == origins[3]
    auth.base_url = "https://unapproved.example"
    assert client.search("dune", auth=auth) == []
    assert auth.base_url == origins[3]
    calls = session.request.call_args_list
    assert [call.args[1] for call in calls] == [
        f"{origin}/eapi/{path}" for path in ("user/login", "book/search") for origin in origins
    ]
    assert all(call.kwargs["allow_redirects"] is False for call in calls)


@pytest.mark.parametrize(
    "reply, expected",
    [
        (_response(payload={"success": 1}), None),
        (_response(302), "HTTP 302"),
        (_response(payload={"success": 0, "error": "secret"}), "Unexpected API response"),
        (_response(payload={}), "Unexpected API response"),
        (requests.Timeout("secret"), "API connection failed"),
    ],
)
def test_mirror_check_is_isolated_and_safe(monkeypatch, reply, expected):
    http = MagicMock()
    http.__enter__.return_value = http
    http.get.side_effect = [reply]
    monkeypatch.setattr(api.requests, "Session", lambda: http)
    assert api.check_mirror("https://api.example:8443/") == expected
    assert http.trust_env is False
    assert http.get.call_args.args == ("https://api.example:8443/eapi/info",)
    kwargs = http.get.call_args.kwargs
    assert kwargs["allow_redirects"] is False
    assert max(kwargs["timeout"]) <= 5
    assert set(kwargs) == {"headers", "allow_redirects", "timeout"}
    assert set(kwargs["headers"]) == {"User-Agent", "Accept"}


def test_search_raises_instead_of_silently_returning_empty_on_access_denied():
    """Anonymous search is denied by Z-Library. That must surface as an error, not as
    an empty result list that looks like 'no matches'."""
    session = MagicMock()
    session.request.return_value = _response(
        payload={"success": 0, "error": "Access denied", "books": []}
    )
    client = ZlibClient(["https://mirror.example"], session=session)

    with pytest.raises(ZlibError, match="Access denied"):
        client.search("harry potter")


def test_search_returns_empty_list_for_a_genuine_zero_result_response():
    session = MagicMock()
    session.request.return_value = _response(
        payload={"success": 1, "books": [], "exactBooksCount": 0}
    )
    client = ZlibClient(["https://mirror.example"], session=session)
    assert client.search("nothing matches this") == []


def test_search_sends_the_authenticated_session_headers():
    session = MagicMock()
    session.request.return_value = _response(payload={"success": 1, "books": []})
    client = ZlibClient(["https://mirror.example"], session=session)

    auth = api.ZlibSession(
        account=ZlibAccount(email="a@example.com", password="pw"),
        base_url="https://mirror.example",
        user_id="42",
        user_key="secret",
        downloads_left=5,
        downloads_limit=10,
    )
    client.search("dune", auth=auth)

    kwargs = session.request.call_args.kwargs
    assert kwargs["headers"]["remix-userid"] == "42"
    assert kwargs["headers"]["remix-userkey"] == "secret"
