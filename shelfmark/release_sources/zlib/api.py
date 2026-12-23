"""Z-Library API client with multi-account login and daily-quota rotation.

Z-Library requires a logged-in account to download a file (search and book lookup work
without one). This module logs into whichever configured accounts are not known to be
quota-exhausted today, in the order they were entered, and rotates to the next account
the moment one reports its daily download limit has been reached. Exhaustion is recorded
to disk (keyed by email + UTC date) so a restart does not retry an account the site
already turned down today.

Each configured mirror is tried as an HTTPS API origin; downloads and search both fail
over to the next configured mirror on error.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from shelfmark.core.logger import setup_logger

logger = setup_logger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_TIMEOUT = (10, 30)
_LOGIN_PATH = "/eapi/user/login"
_SEARCH_PATH = "/eapi/book/search"

# Tried after the user's configured mirror(s), in order, only when those did not answer
# JSON. These are known to serve Z-Library's /eapi directly rather than sitting behind
# the browser check its content-facing mirrors use - a user's bookmarked mirror is
# content-facing more often than not, so this is what makes login/search/download work
# without asking them to find and configure a separate API host themselves.
_FALLBACK_MIRRORS = (
    "https://zlib.li",
    "https://z-lib.bz",
    "https://z-library.ec",
    "https://article.sk",
    "https://articles.sk",
)


def normalize_mirror(base: str) -> str | None:
    """Return a configured mirror as a bare HTTPS origin, or None if malformed."""
    if not isinstance(base, str) or not re.fullmatch(r"[\x21-\x7e]+", base):
        return None
    try:
        parts = urlsplit(base)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or parts.scheme != "https" or port == 0 or "%" in host:
        return None
    if ":" in host:  # urlsplit validates bracketed IPv6 addresses.
        host = f"[{host}]"
    elif len(host) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")
    ):
        return None
    origin = f"https://{host}" + (f":{port}" if port else "")
    if base.lower() not in (origin, origin + "/"):
        return None
    return f"https://{host}" if port == 443 else origin


def check_mirror(base: str) -> str | None:
    """Probe a single configured mirror without accounts, cookies or netrc credentials."""
    origin = normalize_mirror(base)
    if not origin:
        return "Invalid HTTPS Z-Library mirror URL."
    try:
        with requests.Session() as http:
            http.trust_env = False
            response = http.get(
                f"{origin}/eapi/info",
                headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
                timeout=(3, 5),
                allow_redirects=False,
            )
        if response.status_code != 200:
            return f"HTTP {response.status_code}"
        payload = response.json()
    except ValueError:
        return "Invalid JSON response"
    except requests.RequestException:
        return "API connection failed"
    if not isinstance(payload, dict) or payload.get("success") != 1 or payload.get("error"):
        return "Unexpected API response"
    return None


class ZlibError(Exception):
    """Base error for Z-Library API failures."""


class ZlibAuthError(ZlibError):
    """Raised when login fails for an account (bad credentials, account banned, ...)."""


class ZlibQuotaExceededError(ZlibError):
    """Raised when an account has used up its daily download quota."""


class ZlibUnavailableError(ZlibError):
    """Raised when no configured mirror could be reached at all."""


@dataclass(frozen=True)
class ZlibAccount:
    """One configured Z-Library login."""

    email: str
    password: str


@dataclass(frozen=True)
class ZlibBook:
    """A search result or resolved book from the Z-Library API."""

    id: str
    hash: str
    title: str
    authors: list[str]
    year: str | None
    language: str | None
    extension: str | None
    filesize: str | None
    publisher: str | None
    cover: str | None
    description: str | None
    quality_score: float | None = None
    interest_score: float | None = None


@dataclass
class ZlibSession:
    account: ZlibAccount
    base_url: str
    user_id: str
    user_key: str
    downloads_left: int | None
    downloads_limit: int | None


def parse_accounts(raw: object) -> list[ZlibAccount]:
    """Parse the ``ZLIB_ACCOUNTS`` table field value into account records.

    Rows with no email or no password are skipped; later rows reusing an already-seen
    email are skipped too, since a duplicate login only wastes a slot in the rotation.
    """
    if not isinstance(raw, list):
        return []

    accounts: list[ZlibAccount] = []
    seen: set[str] = set()
    for row in raw:
        if not isinstance(row, dict):
            continue
        email = str(row.get("email") or "").strip()
        password = str(row.get("password") or "").strip()
        if not email or not password:
            continue
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        accounts.append(ZlibAccount(email=email, password=password))
    return accounts


def _today_utc() -> str:
    return datetime.now(UTC).date().isoformat()


class _ExhaustionStore:
    """Persists which accounts hit their daily quota, and on what UTC date.

    An account recorded as exhausted "today" is skipped by the rotation until the date
    changes, at which point it is treated as available again - the quota resets daily
    rather than on a timer we can observe directly.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _read(self) -> dict[str, str]:
        try:
            raw = json.loads(self._path.read_text("utf-8"))
        except OSError, ValueError:
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items()}

    def _write(self, data: dict[str, str]) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_suffix(f"{self._path.suffix}.tmp-{os.getpid()}")
            tmp_path.write_text(json.dumps(data), "utf-8")
            tmp_path.replace(self._path)
        except OSError:
            logger.warning("Could not persist Z-Library account quota state", exc_info=True)

    def is_exhausted_today(self, email: str) -> bool:
        with self._lock:
            return self._read().get(email.lower()) == _today_utc()

    def mark_exhausted(self, email: str) -> None:
        with self._lock:
            data = self._read()
            data[email.lower()] = _today_utc()
            self._write(data)

    def clear(self, email: str) -> None:
        with self._lock:
            data = self._read()
            if data.pop(email.lower(), None) is not None:
                self._write(data)


def _state_path() -> Path:
    from shelfmark.config.env import CONFIG_DIR

    return Path(CONFIG_DIR) / "zlib_account_state.json"


_store_lock = threading.Lock()
_store: _ExhaustionStore | None = None


def _get_store() -> _ExhaustionStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = _ExhaustionStore(_state_path())
        return _store


def is_account_exhausted(email: str) -> bool:
    """Whether ``email`` has already reported a reached quota today."""
    return _get_store().is_exhausted_today(email)


def mark_account_exhausted(email: str) -> None:
    """Record that ``email`` has reached its daily download quota today."""
    _get_store().mark_exhausted(email)


def available_accounts(accounts: list[ZlibAccount]) -> list[ZlibAccount]:
    """Accounts not already known to be exhausted today, in configured order."""
    store = _get_store()
    return [account for account in accounts if not store.is_exhausted_today(account.email)]


def _parse_score(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        score = float(value)
    except ValueError, OverflowError:
        return None
    return score if 0 < score <= 5 else None


def _book_from_payload(raw: dict[str, Any]) -> ZlibBook | None:
    title = str(raw.get("title") or "").strip()
    book_id = str(raw.get("id") or "").strip()
    book_hash = str(raw.get("hash") or "").strip()
    if not title or not book_id or not book_hash:
        return None

    authors_raw = raw.get("authors") or raw.get("author")
    authors: list[str] = []
    if isinstance(authors_raw, list):
        for item in authors_raw:
            if isinstance(item, dict):
                name = item.get("author") or item.get("name")
                if name:
                    authors.append(str(name))
            elif item:
                authors.append(str(item))
    elif isinstance(authors_raw, str):
        authors = [part.strip() for part in re.split(r"\s*[;,]\s*", authors_raw) if part.strip()]

    cover = raw.get("cover")
    if isinstance(cover, str) and cover.startswith("//"):
        cover = f"https:{cover}"

    return ZlibBook(
        id=book_id,
        hash=book_hash,
        title=title,
        authors=authors,
        year=str(raw.get("year")).strip() or None if raw.get("year") else None,
        language=str(raw.get("language")).strip() or None if raw.get("language") else None,
        extension=str(raw.get("extension")).strip().lower() or None
        if raw.get("extension")
        else None,
        filesize=str(raw.get("filesizeString") or raw.get("filesize") or "").strip() or None,
        publisher=str(raw.get("publisher")).strip() or None if raw.get("publisher") else None,
        cover=str(cover).strip() or None if cover else None,
        description=str(raw.get("description")).strip() or None if raw.get("description") else None,
        quality_score=_parse_score(raw.get("qualityScore")),
        interest_score=_parse_score(raw.get("interestScore")),
    )


class ZlibClient:
    """Talks to the Z-Library JSON API across the configured mirrors, failing over on error.

    Accounts are logged into lazily and cached in memory for the life of the client
    instance. A fresh ``ZlibClient()`` per search/download keeps this simple and avoids
    holding stale sessions across requests; login is one cheap POST.
    """

    def __init__(self, base_urls: list[str], *, session: requests.Session | None = None) -> None:
        configured = list(
            dict.fromkeys(origin for url in base_urls if (origin := normalize_mirror(url)))
        )
        # Known-working API hosts as a fallback for when every configured mirror turns
        # out to be content-only (see _FALLBACK_MIRRORS above).
        self._base_urls = configured + [
            host for host in _FALLBACK_MIRRORS if host not in configured
        ]
        self._http = session or requests.Session()
        self._sessions: dict[str, ZlibSession] = {}

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: ZlibSession | None = None,
        data: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Return ``(payload, base_url)`` - callers that cache a session need to know
        which base actually answered, not just the first configured one."""
        if not self._base_urls:
            msg = "No valid Z-Library mirror is configured"
            raise ZlibUnavailableError(msg)

        headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
        cookies: dict[str, str] = {}
        if auth is not None:
            headers["remix-userid"] = auth.user_id
            headers["remix-userkey"] = auth.user_key
            cookies = {"remix_userid": auth.user_id, "remix_userkey": auth.user_key}

        bases = [auth.base_url] if auth and auth.base_url in self._base_urls else []
        bases += [url for url in self._base_urls if url not in bases]

        errors: list[str] = []
        for base in bases:
            try:
                response = self._http.request(
                    method,
                    f"{base}{path}",
                    data=data if method == "POST" else None,
                    params=data if method == "GET" else None,
                    headers=headers,
                    cookies=cookies,
                    timeout=_TIMEOUT,
                    allow_redirects=False,
                )
            except requests.exceptions.RequestException as exc:
                errors.append(f"{base}: {type(exc).__name__}")
                continue

            status = response.status_code
            if path == _LOGIN_PATH and status == 401:
                raise ZlibAuthError("Login rejected")
            if not 200 <= status < 300 and not (path == _LOGIN_PATH and status in (400, 403, 422)):
                errors.append(f"{base}: HTTP {response.status_code}")
                continue

            try:
                payload = response.json()
            except ValueError:
                errors.append(f"{base}: non-JSON response")
                continue

            if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
                inner = payload["response"]
                if "success" in payload:
                    inner.setdefault("success", payload["success"])
                if payload.get("success") == 0 or payload.get("error"):
                    inner["success"] = 0
                    inner["error"] = payload.get("error") or inner.get("error")
                payload = inner

            if not isinstance(payload, dict):
                errors.append(f"{base}: unexpected response shape")
                continue

            failed = payload.get("success") in (0, "0") or payload.get("error")
            if path == _LOGIN_PATH:
                if failed:
                    raise ZlibAuthError("Login rejected")
                user = payload.get("user")
                valid = (
                    status < 300
                    and payload.get("success") == 1
                    and isinstance(user, dict)
                    and user.get("id")
                    and user.get("remix_userkey")
                )
            elif path == _SEARCH_PATH:
                if failed:
                    errors.append(f"{base}: Access denied or search failed")
                    continue
                valid = isinstance(payload.get("books"), list)
            else:
                file_info = payload.get("file")
                valid = isinstance(file_info, dict) and (
                    file_info.get("allowDownload") is False
                    or (
                        not failed
                        and (file_info.get("downloadLink") or file_info.get("download_link"))
                    )
                )
            if not valid:
                errors.append(f"{base}: unexpected API response")
                continue

            if auth is not None and base != auth.base_url:
                # A fresh base answered for an authenticated request whose pinned base
                # failed - the caller still needs the pin to stay with what actually works.
                auth.base_url = base
            return payload, base

        msg = "Every configured Z-Library mirror failed: " + "; ".join(errors)
        raise ZlibUnavailableError(msg)

    def login(self, account: ZlibAccount, *, require_quota: bool = True) -> ZlibSession:
        """Log in ``account``, caching the session for the life of this client.

        ``require_quota=False`` is for callers that only need an authenticated session
        (search does not consume download quota and must keep working once an account
        has spent its daily downloads). It still records the exhausted state, but does
        not raise ``ZlibQuotaExceededError``.
        """
        cached = self._sessions.get(account.email.lower())
        if cached is not None:
            if require_quota and cached.downloads_left == 0:
                msg = f"{account.email} has no downloads left today"
                raise ZlibQuotaExceededError(msg)
            return cached

        payload, answered_base = self._request(
            "POST", _LOGIN_PATH, data={"email": account.email, "password": account.password}
        )
        user = payload.get("user") if isinstance(payload.get("user"), dict) else None
        if not payload.get("success") or not user:
            message = str(payload.get("error") or "Login failed")
            raise ZlibAuthError(message)

        user_id = str(user.get("id") or "")
        user_key = str(user.get("remix_userkey") or "")
        if not user_id or not user_key:
            msg = "Z-Library login succeeded but returned no session token"
            raise ZlibAuthError(msg)

        limit = user.get("downloads_limit")
        today = user.get("downloads_today")
        downloads_limit = (
            int(limit) if isinstance(limit, int | float | str) and str(limit).isdigit() else None
        )
        downloads_today = (
            int(today) if isinstance(today, int | float | str) and str(today).isdigit() else None
        )
        downloads_left = (
            max(downloads_limit - downloads_today, 0)
            if downloads_limit is not None and downloads_today is not None
            else None
        )

        zlib_session = ZlibSession(
            account=account,
            base_url=answered_base,
            user_id=user_id,
            user_key=user_key,
            downloads_left=downloads_left,
            downloads_limit=downloads_limit,
        )
        self._sessions[account.email.lower()] = zlib_session

        if downloads_left == 0:
            mark_account_exhausted(account.email)
            if require_quota:
                msg = f"{account.email} has no downloads left today"
                raise ZlibQuotaExceededError(msg)

        return zlib_session

    def search(
        self, query: str, *, limit: int = 25, auth: ZlibSession | None = None
    ) -> list[ZlibBook]:
        """Search the Z-Library catalogue.

        Z-Library denies anonymous search (``{"success": 0, "error": "Access denied"}``),
        so ``auth`` should carry a logged-in session; pass one whenever an account is
        configured. A response without a ``books`` list is raised as ``ZlibError`` so a
        broken/denied search is visible instead of looking like "no matches".
        """
        payload, _ = self._request(
            "POST",
            _SEARCH_PATH,
            auth=auth,
            data={"message": query, "page": 1, "limit": limit},
        )
        raw_books = payload.get("books")
        if not isinstance(raw_books, list):
            message = str(payload.get("error") or "Z-Library search returned no book list")
            raise ZlibError(message)
        books: list[ZlibBook] = []
        for raw in raw_books:
            if isinstance(raw, dict):
                book = _book_from_payload(raw)
                if book is not None:
                    books.append(book)
        return books

    def download_link(self, account: ZlibAccount, book_id: str, book_hash: str) -> tuple[str, str]:
        """Resolve the signed file URL for ``book_id``/``book_hash`` using ``account``.

        Returns ``(file_url, base_url)``. Raises ``ZlibQuotaExceededError`` if the
        account's daily limit has been reached, in which case the caller should mark
        the account exhausted and try the next one.
        """
        session = self.login(account)
        payload, _ = self._request("GET", f"/eapi/book/{book_id}/{book_hash}/file", auth=session)
        file_info = payload.get("file") if isinstance(payload.get("file"), dict) else {}

        if file_info.get("allowDownload") is False:
            reason = str(file_info.get("disallowDownloadMessage") or "Daily download limit reached")
            mark_account_exhausted(account.email)
            raise ZlibQuotaExceededError(reason)

        url = file_info.get("downloadLink") or file_info.get("download_link")
        if not url:
            message = str(payload.get("error") or "Z-Library did not return a download link")
            raise ZlibError(message)

        url = str(url)
        if url.startswith("/"):
            url = f"{session.base_url}{url}"
        return url, session.base_url
