"""Tests for WelibSource: availability gating and record normalization."""

from unittest.mock import patch

from shelfmark.release_sources import BrowseRecord
from shelfmark.release_sources.welib.source import WelibSource


def _patched_config(values):
    return patch(
        "shelfmark.release_sources.welib.source.config.get",
        side_effect=lambda k, d=None: values.get(k, d),
    )


def test_is_available_requires_enabled_and_mirror():
    source = WelibSource()
    with (
        _patched_config({"WELIB_SEARCH_ENABLED": True}),
        patch(
            "shelfmark.release_sources.welib.source.mirrors.has_welib_mirror_configuration",
            return_value=True,
        ),
    ):
        assert source.is_available() is True

    with (
        _patched_config({"WELIB_SEARCH_ENABLED": True}),
        patch(
            "shelfmark.release_sources.welib.source.mirrors.has_welib_mirror_configuration",
            return_value=False,
        ),
    ):
        assert source.is_available() is False

    with (
        _patched_config({"WELIB_SEARCH_ENABLED": False}),
        patch(
            "shelfmark.release_sources.welib.source.mirrors.has_welib_mirror_configuration",
            return_value=True,
        ),
    ):
        assert source.is_available() is False


def test_is_available_rejects_truthy_non_bool():
    """A truthy but non-``True`` value (e.g. "yes") must not enable network egress."""
    source = WelibSource()
    with (
        _patched_config({"WELIB_SEARCH_ENABLED": "yes"}),
        patch(
            "shelfmark.release_sources.welib.source.mirrors.has_welib_mirror_configuration",
            return_value=True,
        ),
    ):
        assert source.is_available() is False


def test_record_to_release_namespaces_source_id():
    source = WelibSource()
    record = BrowseRecord(
        id="deadbeef",
        title="Test Book",
        source="welib",
        author="Jane Author",
        format="epub",
        language="en",
        size="1 MB",
    )
    release = source._record_to_release(record)
    assert release.source == "welib"
    assert release.source_id == "welib:deadbeef"
    assert release.indexer == "Welib"
    assert release.download_url is None
    assert release.extra["id"] == "deadbeef"


def test_search_results_are_releases():
    assert WelibSource().search_results_are_releases() is True


def test_search_returns_empty_when_unavailable():
    source = WelibSource()
    with _patched_config({"WELIB_SEARCH_ENABLED": False}):
        assert source.search(book=None, plan=None) == []


def test_search_returns_empty_for_non_ebook_content_type():
    source = WelibSource()
    assert source.search(book=None, plan=None, content_type="audiobook") == []
