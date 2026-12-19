"""Z-Library settings registration.

Z-Library requires a logged-in account to download a file (search alone does not). The
account table takes one or more email/password rows; when more than one is configured,
downloads rotate to the next account as soon as the active one reports its daily
download limit reached, instead of failing the whole source for the rest of the day.
"""

from typing import Any

from shelfmark.core.settings_registry import (
    ActionButton,
    CheckboxField,
    NumberField,
    SettingsField,
    TableField,
    register_settings,
)

_DEFAULT_MAX_RESULTS = 25


def _test_zlib_accounts(current_values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Log into every configured account and report its daily quota."""
    from shelfmark.core import mirrors
    from shelfmark.release_sources.zlib.api import (
        ZlibAuthError,
        ZlibClient,
        ZlibError,
        parse_accounts,
    )

    current_values = current_values or {}
    raw_accounts = current_values.get("ZLIB_ACCOUNTS")
    if raw_accounts is None:
        from shelfmark.core.config import config

        raw_accounts = config.get("ZLIB_ACCOUNTS", [])

    accounts = parse_accounts(raw_accounts)
    if not accounts:
        return {"success": False, "message": "Add at least one Z-Library account"}

    base_urls = mirrors.get_zlib_mirrors()
    if not base_urls:
        return {"success": False, "message": "Add at least one Z-Library mirror in Mirrors"}

    client = ZlibClient(base_urls)
    details: list[str] = []
    any_success = False
    for account in accounts:
        try:
            session = client.login(account)
        except ZlibAuthError as exc:
            details.append(f"{account.email}: login failed ({exc})")
        except ZlibError as exc:
            details.append(f"{account.email}: {exc}")
        else:
            any_success = True
            left = (
                f"{session.downloads_left}/{session.downloads_limit}"
                if session.downloads_left is not None
                else "unknown"
            )
            details.append(f"{account.email}: logged in, downloads left today: {left}")

    summary = (
        f"Logged into {sum('logged in' in d for d in details)}/{len(accounts)} account(s)"
        if any_success
        else "All accounts failed to log in"
    )
    return {"success": any_success, "message": summary, "details": details}


@register_settings("zlib_config", "Z-Library", icon="download", order=48)
def zlib_config_settings() -> list[SettingsField]:
    """Z-Library search and account configuration settings."""
    enabled = {"field": "ZLIB_SEARCH_ENABLED", "value": True}
    return [
        CheckboxField(
            key="ZLIB_SEARCH_ENABLED",
            label="Enable Z-Library Search",
            description=(
                "Search Z-Library's own catalogue directly, using the mirror configured "
                "under Mirrors -> Z-Library. Downloading a file requires a logged-in "
                "Z-Library account below."
            ),
            default=False,
        ),
        TableField(
            key="ZLIB_ACCOUNTS",
            label="Accounts",
            description=(
                "Z-Library accounts to log in with. Adding more than one lets downloads "
                "automatically rotate to the next account once the active one reports its "
                "daily download limit reached, instead of stopping for the rest of the day."
            ),
            columns=[
                {
                    "key": "email",
                    "label": "Email",
                    "type": "text",
                    "placeholder": "you@example.com",
                },
                {
                    "key": "password",
                    "label": "Password",
                    "type": "password",
                    "placeholder": "Password",
                },
            ],
            default=[],
            add_label="Add Account",
            empty_message="No Z-Library accounts configured. Downloads will fail without one.",
            show_when=enabled,
        ),
        ActionButton(
            key="test_zlib_accounts",
            label="Test Accounts",
            description="Log in with every configured account and show its remaining daily quota.",
            style="primary",
            callback=_test_zlib_accounts,
            show_when=enabled,
        ),
        NumberField(
            key="ZLIB_SEARCH_MAX_RESULTS",
            label="Max Results",
            description="Maximum number of results to request per search (1-50).",
            default=_DEFAULT_MAX_RESULTS,
            min_value=1,
            max_value=50,
            show_when=enabled,
        ),
    ]
