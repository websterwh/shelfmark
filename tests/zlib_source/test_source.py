"""Tests for ZlibSource: availability gating (enabled + mirror + account) and normalization."""

from unittest.mock import patch

from shelfmark.release_sources.zlib.api import ZlibBook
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
            "shelfmark.release_sources.zlib.source.mirrors.has_zlib_mirror_configuration",
            return_value=True,
        ),
    ):
        assert source.is_available() is True

    # No account configured -> unavailable even with mirror + enabled.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": []}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.has_zlib_mirror_configuration",
            return_value=True,
        ),
    ):
        assert source.is_available() is False

    # No mirror configured -> unavailable even with an account.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": True, "ZLIB_ACCOUNTS": accounts}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.has_zlib_mirror_configuration",
            return_value=False,
        ),
    ):
        assert source.is_available() is False

    # Disabled -> unavailable regardless of mirror/account.
    with (
        _patched_config({"ZLIB_SEARCH_ENABLED": False, "ZLIB_ACCOUNTS": accounts}),
        patch(
            "shelfmark.release_sources.zlib.source.mirrors.has_zlib_mirror_configuration",
            return_value=True,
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


def test_search_results_are_releases():
    assert ZlibSource().search_results_are_releases() is True


def test_search_returns_empty_when_unavailable():
    source = ZlibSource()
    with _patched_config({"ZLIB_SEARCH_ENABLED": False}):
        assert source.search(book=None, plan=None) == []


def test_search_returns_empty_for_non_ebook_content_type():
    assert ZlibSource().search(book=None, plan=None, content_type="audiobook") == []
