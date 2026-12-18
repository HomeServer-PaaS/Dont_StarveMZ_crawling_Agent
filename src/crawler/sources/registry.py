from __future__ import annotations

from crawler.sources.static_runner import RegisteredSource

# Add a source only after a person confirmed its automated-collection and reuse terms.
# Each entry also needs terms_confirmed=True and a category in STATIC_CATEGORIES.
REGISTERED_SOURCES: tuple[RegisteredSource, ...] = ()
STATIC_CATEGORIES: dict[str, str] = {}
