"""Z-Library release source - searches Z-Library's own catalogue directly.

Previously Z-Library only appeared as a download mirror for results Anna's Archive had
already found (see direct_download/annas_archive.py). This source searches Z-Library's
own catalogue via its JSON API, independent of Anna's Archive. Downloading a result
still requires a logged-in account - see handler.py and api.py for the multi-account,
quota-rotation logic.
"""

from typing import TYPE_CHECKING, ClassVar

from shelfmark.core import mirrors
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.release_sources import (
    ColumnAlign,
    ColumnColorHint,
    ColumnRenderType,
    ColumnSchema,
    Release,
    ReleaseColumnConfig,
    ReleaseProtocol,
    ReleaseSource,
    SourceUnavailableError,
    register_source,
)
from shelfmark.release_sources.zlib.api import (
    ZlibAuthError,
    ZlibBook,
    ZlibClient,
    ZlibError,
    ZlibSession,
    parse_accounts,
)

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
    """Build ordered, de-duplicated search queries from the plan (mirrors AudiobookBay/Libgen)."""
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


@register_source("zlib")
class ZlibSource(ReleaseSource):
    """Release source that searches Z-Library's own catalogue."""

    name = "zlib"
    display_name = "Z-Library"
    supported_content_types: ClassVar[list[str]] = ["ebook"]

    def _configured_mirrors(self) -> list[str]:
        """Mirrors to try, when search is enabled and at least one account is configured."""
        if config.get("ZLIB_SEARCH_ENABLED", False) is not True:
            return []
        if not parse_accounts(config.get("ZLIB_ACCOUNTS", [])):
            return []
        return mirrors.get_zlib_mirrors()

    def is_available(self) -> bool:
        return bool(self._configured_mirrors())

    def search(
        self,
        book: BookMetadata,
        plan: ReleaseSearchPlan,
        *,
        expand_search: bool = False,
        content_type: str = "ebook",
    ) -> list[Release]:
        """Search Z-Library for releases of a book."""
        if content_type != "ebook":
            return []
        base_urls = self._configured_mirrors()
        if not base_urls:
            return []

        queries = _build_query_candidates(plan, book)
        if not queries:
            return []

        max_results = _coerce_positive_int(
            config.get("ZLIB_SEARCH_MAX_RESULTS", _DEFAULT_MAX_RESULTS), _DEFAULT_MAX_RESULTS
        )
        try:
            client = ZlibClient(base_urls)
            session = self._login(client)
            for query in queries:
                books = client.search(query, limit=max_results, auth=session)
                if books:
                    return [self._book_to_release(b) for b in books]
        except ZlibError:
            msg = "Z-Library search failed. Check the configured mirrors and accounts."
            raise SourceUnavailableError(msg) from None
        return []

    def _login(self, client: ZlibClient) -> ZlibSession:
        """Return a logged-in session from any configured account.

        Search does not consume download quota, so an account with zero downloads left
        is still usable here - only accounts that fail authentication are skipped.
        """
        accounts = parse_accounts(config.get("ZLIB_ACCOUNTS", []))
        if not accounts:
            msg = "No Z-Library account is configured"
            raise SourceUnavailableError(msg)

        for account in accounts:
            try:
                return client.login(account, require_quota=False)
            except ZlibAuthError:
                logger.warning("Z-Library login failed, trying next account")

        msg = "No Z-Library account could be authenticated"
        raise SourceUnavailableError(msg)

    def _book_to_release(self, book: ZlibBook) -> Release:
        """Normalize a Z-Library API book into a Release.

        ``source_id`` carries the ``id:hash`` pair the download endpoint needs - both
        are required and neither is a usable standalone identifier.
        """
        return Release(
            source="zlib",
            source_id=f"zlib:{book.id}:{book.hash}",
            title=book.title,
            format=book.extension,
            language=book.language,
            size=book.filesize,
            download_url=None,  # handler resolves a signed link through a logged-in account
            info_url=None,
            protocol=ReleaseProtocol.HTTP,
            indexer="Z-Library",
            content_type="ebook",
            extra={
                "author": ", ".join(book.authors) if book.authors else None,
                "year": book.year,
                "publisher": book.publisher,
                "scores": [
                    f"{label} {score:g}/5"
                    for label, score in (
                        ("Quality", book.quality_score),
                        ("Interest", book.interest_score),
                    )
                    if score is not None
                ],
                "id": book.id,
                "hash": book.hash,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Z-Library search rows are concrete, directly downloadable releases."""
        return True

    def get_column_config(self) -> ReleaseColumnConfig:
        """Show Z-Library scores alongside the standard release details."""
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
                ColumnSchema(
                    key="extra.scores",
                    label="Z-Library scores",
                    render_type=ColumnRenderType.TAGS,
                    align=ColumnAlign.CENTER,
                    width="110px",
                    hide_mobile=False,
                    fallback="",
                ),
            ],
            grid_template="minmax(0,2fr) 60px 80px 80px 110px",
            supported_filters=["format", "language"],
        )
