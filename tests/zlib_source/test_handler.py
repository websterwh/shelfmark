"""Tests for ZlibHandler: id/hash parsing, account rotation on quota exhaustion."""

import io
import threading
from unittest.mock import MagicMock, patch

from shelfmark.core.models import DownloadTask
from shelfmark.release_sources.zlib import handler as zlib_handler
from shelfmark.release_sources.zlib.api import ZlibAuthError, ZlibQuotaExceededError
from shelfmark.release_sources.zlib.handler import ZlibHandler


def _task(task_id, fmt="epub"):
    return DownloadTask(task_id=task_id, source="zlib", title="Dune", format=fmt, size="1 MB")


def _buf(nbytes=20000):
    buf = io.BytesIO(b"x" * nbytes)
    buf.seek(0, io.SEEK_END)
    return buf


def _run(task, tmp_path, *, accounts, mirrors_list, download_link, download_url):
    status = MagicMock()
    cancel = threading.Event()
    config_values = {"ZLIB_ACCOUNTS": accounts, "FILE_ORGANIZATION": "none"}
    with (
        patch.object(zlib_handler, "TMP_DIR", tmp_path),
        patch.object(zlib_handler.config, "get", side_effect=lambda k, d=None: config_values.get(k, d)),
        patch("shelfmark.core.mirrors.get_zlib_mirrors", return_value=mirrors_list),
        patch.object(zlib_handler.ZlibClient, "download_link", side_effect=download_link),
        patch.object(zlib_handler.downloader, "download_url", side_effect=download_url),
    ):
        result = ZlibHandler().download(task, cancel, MagicMock(), status)
    return result, status


def test_download_resolves_and_writes(tmp_path):
    accounts = [{"email": "a@example.com", "password": "pw"}]
    captured = {}

    def download_link(account, book_id, book_hash):
        captured["book_id"] = book_id
        captured["book_hash"] = book_hash
        return "https://mirror.example/dl/x", "https://mirror.example"

    def download_url(link, size, prog, cancel, sel, status, referer=None):
        captured["link"] = link
        captured["referer"] = referer
        return _buf()

    result, _ = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=accounts,
        mirrors_list=["https://mirror.example"],
        download_link=download_link,
        download_url=download_url,
    )
    assert result == str(tmp_path / "123.epub")
    assert captured["book_id"] == "123"
    assert captured["book_hash"] == "abcHash"
    assert captured["link"] == "https://mirror.example/dl/x"
    assert captured["referer"] == "https://mirror.example"


def test_download_rotates_to_next_account_on_quota_exceeded(tmp_path):
    accounts = [
        {"email": "a@example.com", "password": "pw"},
        {"email": "b@example.com", "password": "pw"},
    ]
    attempted_emails = []

    def download_link(account, book_id, book_hash):
        attempted_emails.append(account.email)
        if account.email == "a@example.com":
            raise ZlibQuotaExceededError("limit reached")
        return "https://mirror.example/dl/x", "https://mirror.example"

    result, _ = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=accounts,
        mirrors_list=["https://mirror.example"],
        download_link=download_link,
        download_url=lambda *a, **k: _buf(),
    )
    assert result == str(tmp_path / "123.epub")
    assert attempted_emails == ["a@example.com", "b@example.com"]


def test_download_rotates_past_auth_failure(tmp_path):
    accounts = [
        {"email": "a@example.com", "password": "wrong"},
        {"email": "b@example.com", "password": "pw"},
    ]

    def download_link(account, book_id, book_hash):
        if account.email == "a@example.com":
            raise ZlibAuthError("bad credentials")
        return "https://mirror.example/dl/x", "https://mirror.example"

    result, _ = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=accounts,
        mirrors_list=["https://mirror.example"],
        download_link=download_link,
        download_url=lambda *a, **k: _buf(),
    )
    assert result == str(tmp_path / "123.epub")


def test_download_no_accounts_configured_errors(tmp_path):
    result, status = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=[],
        mirrors_list=["https://mirror.example"],
        download_link=lambda *a, **k: ("x", "y"),
        download_url=lambda *a, **k: _buf(),
    )
    assert result is None
    status.assert_any_call("error", "No Z-Library account is configured")


def test_download_no_mirror_configured_errors(tmp_path):
    result, status = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=[{"email": "a@example.com", "password": "pw"}],
        mirrors_list=[],
        download_link=lambda *a, **k: ("x", "y"),
        download_url=lambda *a, **k: _buf(),
    )
    assert result is None
    status.assert_any_call("error", "No Z-Library mirror is configured")


def test_download_all_accounts_exhausted_short_circuits(tmp_path):
    accounts = [{"email": "a@example.com", "password": "pw"}]
    with patch(
        "shelfmark.release_sources.zlib.handler.available_accounts", return_value=[]
    ):
        result, status = _run(
            _task("zlib:123:abcHash"),
            tmp_path,
            accounts=accounts,
            mirrors_list=["https://mirror.example"],
            download_link=lambda *a, **k: ("x", "y"),
            download_url=lambda *a, **k: _buf(),
        )
    assert result is None
    status.assert_any_call("error", "Every Z-Library account has reached its daily limit")


def test_download_cancelled_before_start(tmp_path):
    status = MagicMock()
    cancel = threading.Event()
    cancel.set()
    with patch.object(zlib_handler, "TMP_DIR", tmp_path):
        result = ZlibHandler().download(_task("zlib:123:abcHash"), cancel, MagicMock(), status)
    assert result is None
    status.assert_any_call("cancelled", "Cancelled")


def test_download_too_small_file_is_rejected(tmp_path):
    result, status = _run(
        _task("zlib:123:abcHash"),
        tmp_path,
        accounts=[{"email": "a@example.com", "password": "pw"}],
        mirrors_list=["https://mirror.example"],
        download_link=lambda *a, **k: ("https://mirror.example/dl/x", "https://mirror.example"),
        download_url=lambda *a, **k: _buf(100),
    )
    assert result is None
    status.assert_any_call("error", "All Z-Library accounts failed")
