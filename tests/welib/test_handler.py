"""Tests for WelibHandler: id prefix stripping, download-hop resolution, cancellation."""

import io
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

from shelfmark.core.models import DownloadTask
from shelfmark.release_sources.welib import handler as welib_handler
from shelfmark.release_sources.welib.handler import WelibHandler
from tests.welib import sample_html as html


def _task(task_id, fmt="epub"):
    return DownloadTask(task_id=task_id, source="welib", title="Test Book", format=fmt, size="1 MB")


def _buf(nbytes=20000):
    buf = io.BytesIO(b"x" * nbytes)
    buf.seek(0, io.SEEK_END)
    return buf


def _run(task, tmp_path, *, mirrors_list, resolve_download_url, download_url):
    status = MagicMock()
    cancel = threading.Event()
    with (
        patch.object(welib_handler, "TMP_DIR", tmp_path),
        patch.object(
            welib_handler.config,
            "get",
            side_effect=lambda k, d=None: "none" if k == "FILE_ORGANIZATION" else d,
        ),
        patch("shelfmark.core.mirrors.get_welib_mirrors", return_value=mirrors_list),
        patch.object(welib_handler.scraper, "resolve_download_url", side_effect=resolve_download_url),
        patch.object(welib_handler.downloader, "download_url", side_effect=download_url),
    ):
        result = WelibHandler().download(task, cancel, MagicMock(), status)
    return result, status


def test_download_strips_prefix_resolves_and_writes(tmp_path):
    captured = {}

    def resolve_download_url(record_id, mirrors, cancel_flag=None, status_callback=None):
        captured["record_id"] = record_id
        return "https://files.example/book.epub", "https://welib.example/md5/" + record_id

    def download_url(link, size, prog, cancel, sel, status, referer=None):
        captured["link"] = link
        captured["referer"] = referer
        return _buf()

    result, _ = _run(
        _task(f"welib:{html.RECORD_ID}"),
        tmp_path,
        mirrors_list=["https://welib.example"],
        resolve_download_url=resolve_download_url,
        download_url=download_url,
    )
    expected = tmp_path / f"{html.RECORD_ID}.epub"
    assert result == str(expected)
    assert expected.exists()
    assert captured["record_id"] == html.RECORD_ID
    assert captured["link"] == "https://files.example/book.epub"


def test_download_no_mirror_configured_errors(tmp_path):
    result, status = _run(
        _task(f"welib:{html.RECORD_ID}"),
        tmp_path,
        mirrors_list=[],
        resolve_download_url=lambda *a, **k: ("x", "y"),
        download_url=lambda *a, **k: _buf(),
    )
    assert result is None
    status.assert_any_call("error", "No Welib mirror is configured")


def test_download_resolution_failure_errors(tmp_path):
    result, status = _run(
        _task(f"welib:{html.RECORD_ID}"),
        tmp_path,
        mirrors_list=["https://welib.example"],
        resolve_download_url=lambda *a, **k: None,
        download_url=lambda *a, **k: _buf(),
    )
    assert result is None
    status.assert_any_call("error", "Welib did not return a download link")


def test_download_too_small_file_is_rejected(tmp_path):
    result, status = _run(
        _task(f"welib:{html.RECORD_ID}"),
        tmp_path,
        mirrors_list=["https://welib.example"],
        resolve_download_url=lambda *a, **k: ("https://files.example/book.epub", "ref"),
        download_url=lambda *a, **k: _buf(100),
    )
    assert result is None
    status.assert_any_call("error", "Welib download failed or returned an invalid file")


def test_download_cancelled_before_start(tmp_path):
    status = MagicMock()
    cancel = threading.Event()
    cancel.set()
    with (
        patch.object(welib_handler, "TMP_DIR", tmp_path),
        patch("shelfmark.core.mirrors.get_welib_mirrors", return_value=["https://welib.example"]),
    ):
        result = WelibHandler().download(_task(f"welib:{html.RECORD_ID}"), cancel, MagicMock(), status)
    assert result is None
    status.assert_any_call("cancelled", "Cancelled")


def test_hostile_format_cannot_escape_tmp_dir(tmp_path):
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    (tmp_path / "config").mkdir()
    task = DownloadTask(
        task_id=f"welib:{html.RECORD_ID}",
        source="welib",
        title=".",
        format="/../config/x",
        size="1 MB",
    )
    result, _ = _run(
        task,
        tmp_dir,
        mirrors_list=["https://welib.example"],
        resolve_download_url=lambda *a, **k: ("https://files.example/book.epub", "ref"),
        download_url=lambda *a, **k: _buf(),
    )
    assert not (tmp_path / "config" / "x").exists()
    assert result is not None
    assert Path(result).parent == tmp_dir
