"""Tests for the Welib scraper: search table parsing, download-hop resolution."""

from unittest.mock import patch

from shelfmark.release_sources.welib import scraper as welib_scraper
from tests.welib import sample_html as html


def test_search_parses_rows_and_skips_short_rows():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=html.SEARCH_HTML):
        records = welib_scraper.search_welib("test book", ["https://welib.example"])

    assert [r.id for r in records] == [html.RECORD_ID, html.RECORD_ID_2]
    first = records[0]
    assert first.title == "Test Book One"
    assert first.author == "Jane Author"
    assert first.publisher == "Example Press"
    assert first.year == "2021"
    assert first.language == "English"
    assert first.format == "epub"
    assert first.size == "1.1 MB"
    assert first.source_url == f"https://welib.example/md5/{html.RECORD_ID}"


def test_search_respects_max_results():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=html.SEARCH_HTML):
        records = welib_scraper.search_welib(
            "test book", ["https://welib.example"], max_results=1
        )
    assert len(records) == 1


def test_search_falls_through_to_next_mirror_on_empty_page():
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append(url)
        if "dead" in url:
            return ""
        return html.SEARCH_HTML

    with patch.object(welib_scraper.downloader, "html_get_page", side_effect=fake_fetch):
        records = welib_scraper.search_welib(
            "test book", ["https://dead.example", "https://welib.example"]
        )
    assert len(records) == 2
    assert any("welib.example" in url for url in calls)


def test_search_no_table_returns_empty():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=html.NO_TABLE_HTML):
        records = welib_scraper.search_welib("test book", ["https://welib.example"])
    assert records == []


def test_search_all_mirrors_empty_returns_empty():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=""):
        records = welib_scraper.search_welib("test book", ["https://a.example", "https://b.example"])
    assert records == []


def test_fetch_record_by_id_returns_record():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=html.BOOK_PAGE_HTML):
        record = welib_scraper.fetch_record_by_id(html.RECORD_ID, ["https://welib.example"])
    assert record is not None
    assert record.id == html.RECORD_ID
    assert record.title == "Test Book One"


def test_fetch_record_by_id_not_found_returns_none():
    with patch.object(welib_scraper.downloader, "html_get_page", return_value=""):
        record = welib_scraper.fetch_record_by_id(html.RECORD_ID, ["https://welib.example"])
    assert record is None


def test_resolve_download_url_via_interstitial():
    pages = {
        f"https://welib.example/md5/{html.RECORD_ID}": html.BOOK_PAGE_HTML,
        f"https://welib.example/slow_download/{html.RECORD_ID}/0/0": html.INTERSTITIAL_HTML,
    }

    def fake_fetch(url, **kwargs):
        return pages.get(url, "")

    with patch.object(welib_scraper.downloader, "html_get_page", side_effect=fake_fetch):
        resolved = welib_scraper.resolve_download_url(html.RECORD_ID, ["https://welib.example"])

    assert resolved is not None
    file_url, referer = resolved
    assert file_url == "https://files.example/book.epub"
    assert referer == f"https://welib.example/md5/{html.RECORD_ID}"


def test_resolve_download_url_no_download_link_on_book_page_returns_none():
    with patch.object(
        welib_scraper.downloader, "html_get_page", return_value=html.BOOK_PAGE_HTML_NO_DOWNLOAD
    ):
        resolved = welib_scraper.resolve_download_url(html.RECORD_ID, ["https://welib.example"])
    assert resolved is None


def test_resolve_download_url_falls_through_to_next_mirror():
    pages_by_mirror = {
        "https://dead.example": {f"https://dead.example/md5/{html.RECORD_ID}": ""},
        "https://welib.example": {
            f"https://welib.example/md5/{html.RECORD_ID}": html.BOOK_PAGE_HTML,
            f"https://welib.example/slow_download/{html.RECORD_ID}/0/0": html.INTERSTITIAL_HTML,
        },
    }

    def fake_fetch(url, **kwargs):
        for pages in pages_by_mirror.values():
            if url in pages:
                return pages[url]
        return ""

    with patch.object(welib_scraper.downloader, "html_get_page", side_effect=fake_fetch):
        resolved = welib_scraper.resolve_download_url(
            html.RECORD_ID, ["https://dead.example", "https://welib.example"]
        )
    assert resolved is not None
