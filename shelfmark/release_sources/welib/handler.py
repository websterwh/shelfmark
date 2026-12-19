"""Welib download handler - resolves an id to a file via the download-hop cascade.

Selected by ``get_handler(task.source)`` for ``source == "welib"``. Welib needs no
account: it mirrors DirectDownloadHandler's/LibgenHandler's shape (stage into TMP_DIR,
let the orchestrator post-process) but only knows Welib's own ``/md5/<id>`` ->
download-hop path, keyed on the id the search source put in ``source_id``.
"""

from typing import TYPE_CHECKING

from shelfmark.config.env import TMP_DIR
from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.core.models import build_filename, normalize_format, resolve_staged_path
from shelfmark.download import http as downloader
from shelfmark.release_sources import DownloadHandler, register_handler
from shelfmark.release_sources.welib import scraper

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event

    from shelfmark.core.models import DownloadTask

logger = setup_logger(__name__)

# Files under this size are almost certainly an error/challenge page, not a book.
_MIN_VALID_FILE_SIZE = 10 * 1024


@register_handler("welib")
class WelibHandler(DownloadHandler):
    """Download handler for Welib search releases."""

    def download(
        self,
        task: DownloadTask,
        cancel_flag: Event,
        progress_callback: Callable[[float], None],
        status_callback: Callable[[str, str | None], None],
    ) -> str | None:
        """Resolve the id through the configured mirrors and download the file.

        Returns the staged temp path on success (orchestrator handles post-processing)
        or None if every mirror fails.
        """
        from shelfmark.core import mirrors

        try:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
                return None

            # source_id is namespaced "welib:<id>"; strip it back to the bare record id.
            record_id = task.task_id.split(":", 1)[-1].lower()

            mirror_list = mirrors.get_welib_mirrors()
            if not mirror_list:
                status_callback("error", "No Welib mirror is configured")
                return None

            if config.get("FILE_ORGANIZATION", "rename") == "none":
                book_name = f"{record_id}.{normalize_format(task.format) or 'bin'}"
            else:
                book_name = build_filename(task.title, task.author, task.year, task.format)
            book_path = resolve_staged_path(TMP_DIR, book_name)

            resolved = scraper.resolve_download_url(
                record_id,
                mirror_list,
                cancel_flag=cancel_flag,
                status_callback=status_callback,
            )
            if resolved is None:
                status_callback("error", "Welib did not return a download link")
                return None
            file_url, referer = resolved

            data = downloader.download_url(
                file_url,
                task.size or "",
                progress_callback,
                cancel_flag,
                None,
                status_callback,
                referer=referer,
            )
            if not data or data.tell() < _MIN_VALID_FILE_SIZE:
                status_callback("error", "Welib download failed or returned an invalid file")
                return None

            data.seek(0)
            with book_path.open("wb") as file:
                file.write(data.getbuffer())
        except Exception as exc:
            if cancel_flag.is_set():
                status_callback("cancelled", "Cancelled")
            else:
                logger.exception("Error downloading from Welib")
                status_callback("error", str(exc))
            return None
        else:
            return str(book_path)

    def cancel(self, task_id: str) -> bool:
        """Cancellation is handled by the orchestrator via the cancel_flag."""
        return False
