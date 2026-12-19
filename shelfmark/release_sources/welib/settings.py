"""Welib search settings registration."""

from shelfmark.core.settings_registry import (
    CheckboxField,
    NumberField,
    SettingsField,
    register_settings,
)


@register_settings("welib_config", "Welib", icon="download", order=49)
def welib_config_settings() -> list[SettingsField]:
    """Welib search configuration settings."""
    return [
        CheckboxField(
            key="WELIB_SEARCH_ENABLED",
            label="Enable Welib Search",
            description=(
                "Search the Welib catalogue directly, independent of Anna's Archive. "
                "No account is required - uses the Welib mirror configured under Mirrors "
                "for both search and download."
            ),
            default=False,
        ),
        NumberField(
            key="WELIB_SEARCH_MAX_RESULTS",
            label="Max Results",
            description="Maximum number of results to request per search (1-100).",
            default=25,
            min_value=1,
            max_value=100,
            show_when={"field": "WELIB_SEARCH_ENABLED", "value": True},
        ),
    ]
