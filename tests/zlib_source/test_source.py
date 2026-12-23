"""Tests for ZlibSource: availability gating (enabled + mirror + account) and normalization."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from shelfmark.release_sources.zlib.api import ZlibAuthError, ZlibBook
from shelfmark.release_sources.zlib.source import ZlibSource


def _patched_config(values):
    return patch(
        "shelfmark.release_sources.zlib.source.config.get",
        side_effect=lambda k, d=None: values.get(k, d),
    )


def test_is_available_requires_enabled_mirror_and_account():
    source = ZlibSource()
    accounts = [{"email": "a@example.com", "password": "pw"}]

    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": accounts}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=["https://mirror.example"],
        ),
    ):
        assert source.is_available() is True

    # No account configured -> unavailable even with mirror + enabled.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": []}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=["https://mirror.example"],
        ),
    ):
        assert source.is_available() is False

    # No mirror configured -> unavailable even with an account.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": accounts}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=[],
        ),
    ):
        assert source.is_available() is False

    # Disabled -> unavailable regardless of mirror/account.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": False, "ZLIB_ACCOUNTS": accounts}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=["https://mirror.example"],
        ),
    ):
        assert source.is_available() is False


def test_book_to_release_namespaces_source_id_with_id_and_hash():
    source = ZlibSource()
    book = ZlibBook(
        id="123",
        hash="abcHash",
        title="Dune",
        authors=["Frank Herbert"],
        year="1965",
        language="en",
        extension="epub",
        filesize="1.1 MB",
        publisher="Chilton",
        cover=None,
        description=None,
    )
    release = source._book_to_release(book)
    assert release.source == "zlib"
    assert release.source_id == "zlib:123:abcHash"
    assert release.indexer == "Z-Library"
    assert release.download_url is None
    assert release.extra["id"] == "123"
    assert release.extra["hash"] == "abcHash"
    assert release.extra["author"] == "Frank Herbert"
    assert release.extra["scores"] == []


def test_zlib_scores_are_labeled_per_release():
    source = ZlibSource()
    book = replace(_book(), quality_score=4.5, interest_score=5)
    assert source._book_to_release(book).extra["scores"] == ["Quality 4.5/5", "Interest 5/5"]
    interest_only = replace(book, quality_score=None)
    assert source._book_to_release(interest_only).extra["scores"] == ["Interest 5/5"]

    column = next(col for col in source.get_column_config().columns if col.key == "extra.scores")
    assert column.render_type.value == "tags"
    assert not column.hide_mobile
    assert column.fallback == ""


def test_search_results_are_releases():
    assert ZlibSource().search_results_are_releases() is True


def test_search_returns_empty_when_unavailable():
    source = ZlibSource()
    with _patched_config({"ZLIB_SEARCH_ENABLED": False}):
        assert source.search(book=None, plan=None) == []


def test_search_returns_empty_for_non_ebook_content_type():
    assert ZlibSource().search(book=None, plan=None, content_type="audiobook") == []


def _book():
    return ZlibBook(
        id="1",
        hash="h",
        title="Dune",
        authors=["Frank Herbert"],
        year=None,
        language=None,
        extension="epub",
        filesize=None,
        publisher=None,
        cover=None,
        description=None,
    )


def test_search_logs_in_and_searches_with_an_authenticated_session():
    """Z-Library denies anonymous search, so the source must log in first and pass
    the resulting session through to ``client.search``."""
    source = ZlibSource()
    session = object()
    client = MagicMock()
    client.login.return_value = session
    client.search.return_value = [_book()]

    with (
        _patched_config(
            {
                "ZLIB_SEARCH_ENABLED": True,
                "ZLIB_ACCOUNTS": [{"email": "a@example.com", "password": "pw"}],
                "ZLIB_SEARCH_MAX_RESULTS": 5,
            }
        ),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=["https://mirror.example"],
        ),
        patch("shelfmark.release_sources.zlib.source.ZlibClient", return_value=client),
    ):
        releases = source.search(
            book=MagicMock(), plan=SimpleNamespace(manual_query="dune", title_variants=[])
        )

    assert [release.title for release in releases] == ["Dune"]
    client.login.assert_called_once()
    assert client.login.call_args.kwargs["require_quota"] is False
    assert client.search.call_args.kwargs["auth"] is session


def test_search_rotates_past_an_account_that_fails_authentication():
    source = ZlibSource()
    session = object()
    client = MagicMock()
    client.login.side_effect = [ZlibAuthError("bad password"), session]
    client.search.return_value = [_book()]
    accounts = [
        {"email": "a@example.com", "password": "pw"},
        {"email": "b@example.com", "password": "pw"},
    ]

    with (
        _patched_config(
            {"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": accounts, "ZLIB_SEARCH_MAX_RESULTS": 5}
        ),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.get_zlib_mirrors",
            return_value=["https://mirror.example"],
        ),
        patch("shelfmark.release_sources.zlib.source.ZlibClient", return_value=client),
    ):
        releases = source.search(
            book=MagicMock(), plan=SimpleNamespace(manual_query="dune", title_variants=[])
        )

    assert len(releases) == 1
    assert client.login.call_count == 2
