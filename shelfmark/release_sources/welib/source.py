"""Welib release source - searches the Welib catalogue directly.

Previously Welib only appeared as a download mirror for results Anna's Archive had
already found (see direct_download/annas_archive.py). This source searches Welib's own
catalogue, independent of Anna's Archive. Welib needs no account: both search and
download work anonymously, so this source only needs a configured mirror to be
available (see settings.py).
"""

from typing import TYPE_CHECKING, ClassVar

from shelfmark.core import mirrors
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.release_sources import (
    BrowseRecord,
    ColumnAlign,
    ColumnColorHint,
    ColumnRenderType,
    ColumnSchema,
    Release,
    ReleaseColumnConfig,
    ReleaseProtocol,
    ReleaseSource,
    register_source,
)
from shelfmark.release_sources.welib import scraper

if TYPE_CHECKING:
    from shelfmark.core.search_plan import ReleaseSearchPlan
    from shelfmark.metadata_providers import BookMetadata

logger = setup_logger(__name__)

_DEFAULT_MAX_RESULTS = 25


def _coerce_positive_int(value: object, default: int) -> int:
    """Return a positive integer config value or the provided default."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int) and value > 0:
        return value
    return default


def _build_query_candidates(plan: ReleaseSearchPlan, book: BookMetadata) -> list[str]:
    """Build ordered, de-duplicated search queries from the plan (mirrors Libgen/AudiobookBay)."""
    candidates: list[str] = []
    if plan.manual_query:
        candidates.append(plan.manual_query.strip())
    elif plan.title_variants:
        variant = plan.title_variants[0]
        combined = f"{variant.title} {variant.author}".strip()
        title_only = (variant.title or "").strip()
        if combined:
            candidates.append(combined)
        if title_only and title_only.lower() != combined.lower():
            candidates.append(title_only)
    elif book.title:
        candidates.append(book.title.strip())

    deduped: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = candidate.strip()
        if not normalized or normalized.lower() in seen:
            continue
        seen.add(normalized.lower())
        deduped.append(normalized)
    return deduped


@register_source("welib")
class WelibSource(ReleaseSource):
    """Release source that searches the Welib catalogue for downloadable files."""

    name = "welib"
    display_name = "Welib"
    supported_content_types: ClassVar[list[str]] = ["ebook"]

    def is_available(self) -> bool:
        """Available only when explicitly enabled and a Welib mirror is configured."""
        return (
            config.get("WELIB_SEARCH_ENABLED", False) is True
            and mirrors.has_welib_mirror_configuration()
        )

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search Welib for releases of a book."""
        if content_type != "ebook":
            return []
        if not self.is_available():
            return []

        queries = _build_query_candidates(plan, book)
        if not queries:
            return []
        max_results = _coerce_positive_int(
            config.get("WELIB_SEARCH_MAX_RESULTS", _DEFAULT_MAX_RESULTS), _DEFAULT_MAX_RESULTS
        )
        mirror_list = mirrors.get_welib_mirrors()

        for query in queries:
            logger.info("Searching Welib for: %s", query)
            records = scraper.search_welib(query, mirror_list, max_results=max_results)
            if records:
                return [self._record_to_release(record) for record in records]
        return []

    def _record_to_release(self, record: BrowseRecord) -> Release:
        """Normalize a Welib catalogue record into a Release.

        ``source_id`` is namespaced ``welib:<id>`` so the download queue key never
        collides with a direct_download release for the same record.
        """
        return Release(
            source="welib",
            source_id=f"welib:{record.id}",
            title=record.title,
            format=record.format,
            language=record.language,
            size=record.size,
            download_url=None,  # handler resolves the download hop from the record id
            info_url=record.source_url,
            protocol=ReleaseProtocol.HTTP,
            indexer="Welib",
            content_type="ebook",
            extra={
                "author": record.author,
                "year": record.year,
                "id": record.id,
                "language": record.language,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Welib search rows are concrete, directly downloadable releases."""
        return True

    def get_record(
        self,
        record_id: str,
        *,
        fetch_download_count: bool = True,
    ) -> BrowseRecord | None:
        """Resolve a Welib record by (possibly prefixed) id, or None if not found."""
        bare_id = record_id.split(":", 1)[-1].lower()
        return scraper.fetch_record_by_id(bare_id, mirrors.get_welib_mirrors())

    def get_column_config(self) -> ReleaseColumnConfig:
        """Language, format and size badges - same layout as Libgen/Direct Download."""
        return ReleaseColumnConfig(
            columns=[
                ColumnSchema(
                    key="extra.language",
                    label="Language",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="60px",
                    color_hint=ColumnColorHint(type="map", value="language"),
                    uppercase=True,
                ),
                ColumnSchema(
                    key="format",
                    label="Format",
                    render_type=ColumnRenderType.BADGE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                    color_hint=ColumnColorHint(type="map", value="format"),
                    uppercase=True,
                ),
                ColumnSchema(
                    key="size",
                    label="Size",
                    render_type=ColumnRenderType.SIZE,
                    align=ColumnAlign.CENTER,
                    width="80px",
                ),
            ],
            grid_template="minmax(0,2fr) 60px 80px 80px",
            supported_filters=["format", "language"],
        )
