from __future__ import annotations

from crawler.sources.private_sites import BANKSALAD_TOPIC
from crawler.sources.static_board import SourcePolicy
from crawler.sources.static_runner import RegisteredSource

# A person must confirm a source's automated-collection and reuse terms before
# terms_confirmed is switched to True. Until then the runner skips the source
# without any request or database lookup.
REGISTERED_SOURCES: tuple[RegisteredSource, ...] = (
    RegisteredSource(
        "BANKSALAD",
        SourcePolicy(
            start_url=BANKSALAD_TOPIC,
            allowed_hosts=("www.banksalad.com",),
            allowed_path_prefixes=("/articles/",),
        ),
        terms_confirmed=False,
    ),
)
STATIC_CATEGORIES: dict[str, str] = {"BANKSALAD": "청년지원"}
