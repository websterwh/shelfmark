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
    ZlibQuotaExceededError,
    ZlibSession,
    ZlibUnavailableError,
    available_accounts,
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

    def is_available(self) -> bool:
        """Available when enabled, with a configured mirror and at least one account."""
        if config.get("ZLIB_SEARCH_ENABLED", False) is not True:
            return False
        if not mirrors.has_zlib_mirror_configuration():
            return False
        return bool(parse_accounts(config.get("ZLIB_ACCOUNTS", [])))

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
        if not self.is_available():
            return []

        queries = _build_query_candidates(plan, book)
        if not queries:
            return []

        max_results = _coerce_positive_int(
            config.get("ZLIB_SEARCH_MAX_RESULTS", _DEFAULT_MAX_RESULTS), _DEFAULT_MAX_RESULTS
        )
        client = ZlibClient(mirrors.get_zlib_mirrors())

        # Z-Library denies anonymous search, so search through a logged-in account,
        # rotating to the next one exactly as downloads do.
        session = self._login(client)

        for query in queries:
            logger.info("Searching Z-Library for: %s", query)
            try:
                books = client.search(query, limit=max_results, auth=session)
            except ZlibUnavailableError as exc:
                raise SourceUnavailableError(str(exc)) from exc
            except ZlibError as exc:
                logger.warning("Z-Library search failed: %s", exc)
                continue
            if books:
                return [self._book_to_release(b) for b in books]
        return []

    def _login(self, client: ZlibClient) -> ZlibSession:
        """Return a logged-in session from the first usable configured account."""
        accounts = parse_accounts(config.get("ZLIB_ACCOUNTS", []))
        candidates = available_accounts(accounts)
        if not candidates:
            msg = "Every Z-Library account has reached its daily limit"
            raise SourceUnavailableError(msg)

        for account in candidates:
            try:
                return client.login(account)
            except ZlibQuotaExceededError:
                logger.info("Z-Library account %s is quota-exhausted, rotating", account.email)
                continue
            except ZlibAuthError as exc:
                logger.warning("Z-Library login failed for %s: %s", account.email, exc)
                continue
            except ZlibUnavailableError as exc:
                raise SourceUnavailableError(str(exc)) from exc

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
                "id": book.id,
                "hash": book.hash,
            },
        )

    def search_results_are_releases(self) -> bool:
        """Z-Library search rows are concrete, directly downloadable releases."""
        return True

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
