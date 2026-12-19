"""Z-Library download handler - resolves id/hash to a file via a logged-in account.

Selected by ``get_handler(task.source)`` for ``source == "zlib"``. It mirrors
LibgenHandler's shape (stage into TMP_DIR, let the orchestrator post-process) but needs
an authenticated account: it tries each configured account in order, skipping any
already known to be quota-exhausted today, and rotates to the next one the moment the
active account reports its daily limit reached.
"""

from typing import TYPE_CHECKING

from shelfmark.config.env import TMP_DIR
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import build_filename, normalize_format, resolve_staged_path
from shelfmark.download import http as downloader
from shelfmark.release_sources import DownloadHandler, register_handler
from shelfmark.release_sources.zlib.api import (
    ZlibAuthError,
    ZlibClient,
    ZlibError,
    ZlibQuotaExceededError,
    available_accounts,
    parse_accounts,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event

    from shelfmark.core.models import DownloadTask

logger = setup_logger(__name__)

# Files under this size are almost certainly an error/challenge page, not a book.
_MIN_VALID_FILE_SIZE = 10 * 1024


@register_handler("zlib")
class ZlibHandler(DownloadHandler):
    """Download handler for Z-Library search releases."""

    def download(
        self,
        task: DownloadTask,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> str | None:
        """Resolve a file link through the next available account and download it.

        Returns the staged temp path on success, or None if every account/attempt
        fails.
        """
        from shelfmark.core import mirrors

        try:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return None

            # source_id is namespaced "zlib:<id>:<hash>".
            _, book_id, book_hash = task.task_id.split(":", 2)

            accounts = parse_accounts(config.get("ZLIB_ACCOUNTS", []))
            if not accounts:
                status_callback("error", "No Z-Library account is configured")
                return None

            base_urls = mirrors.get_zlib_mirrors()
            if not base_urls:
                status_callback("error", "No Z-Library mirror is configured")
                return None

            if config.get("FILE_ORGANIZATION", "rename") == "none":
                book_name = f"{book_id}.{normalize_format(task.format) or 'bin'}"
            else:
                book_name = build_filename(task.title, task.author, task.year, task.format)
            book_path = resolve_staged_path(TMP_DIR, book_name)

            client = ZlibClient(base_urls)
            candidates = available_accounts(accounts)
            if not candidates:
                status_callback("error", "Every Z-Library account has reached its daily limit")
                return None

            for account in candidates:
                if cancel_flag.is_set():
                    status_callback("cancelled", "Cancelled")
                    return None

                status_callback("resolving", f"Resolving Z-Library ({account.email})")
                try:
                    file_url, base_url = client.download_link(account, book_id, book_hash)
                except ZlibQuotaExceededError:
                    logger.info("Z-Library account %s is quota-exhausted, rotating", account.email)
                    continue
                except ZlibAuthError:
                    logger.warning("Z-Library login failed for %s, trying next account", account.email)
                    continue
                except ZlibError as exc:
                    logger.warning("Z-Library resolution failed for %s: %s", account.email, exc)
                    continue

                data = downloader.download_url(
                    file_url,
                    task.size or "",
                    progress_callback,
                    cancel_flag,
                    None,
                    status_callback,
                    referer=base_url,
                )
                if not data:
                    continue
                if data.tell() < _MIN_VALID_FILE_SIZE:
                    logger.warning("Z-Library file too small from %s, treating as failure", base_url)
                    continue

                data.seek(0)
                with book_path.open("wb") as file:
                    file.write(data.getbuffer())
                return str(book_path)
        except Exception as exc:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
            else:
                logger.exception("Error downloading from Z-Library")
                status_callback("error", str(exc))
            return None
        else:
            status_callback("error", "All Z-Library accounts failed")
            return None

    def cancel(self, task_id: str) -> bool:
        """Cancellation is handled by the orchestrator via the cancel_flag."""
        return False
