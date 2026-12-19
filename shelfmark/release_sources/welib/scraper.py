"""Welib search and download-link resolution.

Welib mirrors an Anna's Archive-shaped catalogue: a ``/search?q=`` results table whose
title links point at ``/md5/<id>``, and a book page whose download links eventually
resolve to a real file URL after one more hop (a "ready to download" interstitial, the
same shape Anna's Archive's own slow partner servers use). The whole site sits behind
Cloudflare, so every page goes through ``html_get_page`` and its bypasser handoff, the
same as OceanofPDF.

This module is intentionally self-contained (duplicating the small amount of table/link
parsing it needs) rather than importing direct_download internals, matching the
convention the Libgen and OceanofPDF standalone sources already use.
"""

import re
from typing import TYPE_CHECKING
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from shelfmark.core.logger import setup_logger
from shelfmark.download import http as downloader
from shelfmark.download import network

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event

    from shelfmark.release_sources import BrowseRecord

logger = setup_logger(__name__)

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")
# A result row that is actually a book carries a title-link to a record page and at
# least this many cells of metadata; fewer than that is a header row or a filler ad.
_MIN_RESULT_CELLS = 5
_DOWNLOAD_LINK_PATTERN = re.compile(
    r"/(?:slow_download|fast_download|auto_download|dyn/api/fast_download)"
)
_DOWNLOAD_TEXT_PATTERN = re.compile(r"download\s*now", re.IGNORECASE)


def _get_attr(tag: Tag, attr: str) -> str | None:
    value = tag.get(attr)
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and isinstance(value[0], str):
        return value[0]
    return None


def _first_text(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    text = tag.get_text(" ", strip=True)
    return text or None


def _extract_result_row(row: Tag, base_url: str) -> BrowseRecord | None:
    """Extract one Welib search result row into a ``BrowseRecord``."""
    from shelfmark.release_sources import BrowseRecord

    anchors = row.find_all("a", href=True)
    cells = row.find_all("td")
    if not anchors or len(cells) < _MIN_RESULT_CELLS:
        return None

    record_id = None
    for anchor in anchors:
        href = _get_attr(anchor, "href") or ""
        candidate = href.rstrip("/").rsplit("/", 1)[-1]
        if _RECORD_ID_PATTERN.match(candidate):
            record_id = candidate.lower()
            break
    if not record_id:
        return None

    title_span = cells[1].find("span") if len(cells) > 1 else None
    title = _first_text(title_span) or _first_text(cells[1]) if len(cells) > 1 else None
    if not title:
        return None

    author = _first_text(cells[2].find("span")) if len(cells) > 2 else None
    publisher = _first_text(cells[3].find("span")) if len(cells) > 3 else None
    year = _first_text(cells[4].find("span")) if len(cells) > 4 else None
    language = _first_text(cells[7].find("span")) if len(cells) > 7 else None
    content = _first_text(cells[8].find("span")) if len(cells) > 8 else None
    file_format = _first_text(cells[9].find("span")) if len(cells) > 9 else None
    size = _first_text(cells[10].find("span")) if len(cells) > 10 else None

    preview_img = cells[0].find("img") if cells else None
    preview = _get_attr(preview_img, "src") if isinstance(preview_img, Tag) else None
    if preview:
        preview = urljoin(base_url, preview)

    return BrowseRecord(
        id=record_id,
        title=title,
        source="welib",
        author=author,
        publisher=publisher,
        year=year,
        language=(language or "").split("[")[0].strip() or None,
        content=content.lower() if content else None,
        format=(file_format or "").lower() or None,
        size=size,
        preview=preview,
        source_url=f"{base_url.rstrip('/')}/md5/{record_id}",
    )


def _parse_search_page(html: str, base_url: str, max_results: int) -> list[BrowseRecord]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if not isinstance(table, Tag):
        return []

    records: list[BrowseRecord] = []
    for row in table.find_all("tr"):
        if not isinstance(row, Tag):
            continue
        record = _extract_result_row(row, base_url)
        if record is not None:
            records.append(record)
        if len(records) >= max_results:
            break
    return records


def search_welib(
    query: str,
    mirror_list: list[str],
    *,
    max_results: int = 25,
    cancel_flag: Event | None = None,
) -> list[BrowseRecord]:
    """Search Welib for ``query`` across the configured mirrors, first to answer wins."""
    selector = network.AAMirrorSelector()
    for base_url in mirror_list:
        search_url = f"{base_url.rstrip('/')}/search?q={quote(query)}"
        response = downloader.html_get_page(
            search_url,
            selector=selector,
            cancel_flag=cancel_flag,
            allow_bypasser_fallback=True,
            include_response_url=True,
        )
        html = response[0] if isinstance(response, tuple) else response
        if not html:
            continue
        records = _parse_search_page(html, base_url, max_results)
        if records:
            return records
    return []


def fetch_record_by_id(
    record_id: str, mirror_list: list[str], *, cancel_flag: Event | None = None
) -> BrowseRecord | None:
    """Fetch a single Welib record by its id (md5), trying each mirror in turn."""
    from shelfmark.release_sources import BrowseRecord

    record_id = record_id.lower()
    selector = network.AAMirrorSelector()
    for base_url in mirror_list:
        url = f"{base_url.rstrip('/')}/md5/{record_id}"
        response = downloader.html_get_page(
            url,
            selector=selector,
            cancel_flag=cancel_flag,
            allow_bypasser_fallback=True,
        )
        html = response[0] if isinstance(response, tuple) else response
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")
        title_tag = soup.find(["h1", "title"])
        title = _first_text(title_tag) if isinstance(title_tag, Tag) else None
        if not title:
            continue
        return BrowseRecord(
            id=record_id,
            title=title,
            source="welib",
            source_url=url,
        )
    return None


def _is_file_response(headers: dict[str, str]) -> bool:
    content_type = headers.get("content-type", "").lower()
    return not content_type.startswith("text/html")


def resolve_download_url(
    record_id: str,
    mirror_list: list[str],
    *,
    cancel_flag: Event | None = None,
    status_callback: Callable[[str, str | None], None] | None = None,
) -> tuple[str, str] | None:
    """Resolve ``record_id`` to a real file URL. Returns ``(file_url, referer)``.

    Welib's book page links to a download hop (``/slow_download/...``, etc.). That hop
    is sometimes the file itself and sometimes an interstitial whose own "Download now"
    link is the real file - the same two shapes Anna's Archive's own partner servers
    use. Both are handled here without assuming which one a given mirror serves.
    """
    selector = network.AAMirrorSelector()
    record_id = record_id.lower()

    for base_url in mirror_list:
        book_url = f"{base_url.rstrip('/')}/md5/{record_id}"
        if status_callback:
            status_callback("resolving", "Fetching Welib book page")
        response = downloader.html_get_page(
            book_url,
            selector=selector,
            cancel_flag=cancel_flag,
            allow_bypasser_fallback=True,
        )
        html = response[0] if isinstance(response, tuple) else response
        if not html:
            continue

        soup = BeautifulSoup(html, "html.parser")
        hop_url = None
        for anchor in soup.find_all("a", href=True):
            href = _get_attr(anchor, "href") or ""
            if _DOWNLOAD_LINK_PATTERN.search(href):
                hop_url = urljoin(book_url, href)
                break
        if not hop_url:
            continue

        if status_callback:
            status_callback("resolving", "Resolving Welib download link")
        hop_response = downloader.html_get_page(
            hop_url,
            selector=selector,
            cancel_flag=cancel_flag,
            allow_bypasser_fallback=True,
            include_response_url=True,
        )
        hop_html = hop_response[0] if isinstance(hop_response, tuple) else hop_response
        if not hop_html:
            continue

        hop_soup = BeautifulSoup(hop_html, "html.parser")
        final_url = None
        for anchor in hop_soup.find_all("a", href=True):
            href = _get_attr(anchor, "href") or ""
            if _DOWNLOAD_TEXT_PATTERN.search(anchor.get_text(" ", strip=True)) or href.startswith(
                ("http://", "https://")
            ) and anchor.get("download") is not None:
                final_url = urljoin(hop_url, href)
                break

        if final_url is None and urlparse(hop_url).path not in ("", "/"):
            # The hop itself may already be the file (no interstitial on this mirror).
            final_url = hop_url

        if final_url:
            return final_url, book_url

    return None
