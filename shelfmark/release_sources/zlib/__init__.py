"""Z-Library release source package.

Importing this package registers the ``zlib`` release source, its download handler, and
its settings tab. Nothing else needs to import ``source``/``handler``/``settings``
directly; they only need to run once so the decorators fire.
"""

from shelfmark.release_sources.zlib import handler, settings, source  # noqa: F401
