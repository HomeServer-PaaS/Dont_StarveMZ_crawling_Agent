from __future__ import annotations

import hashlib
import ipaddress
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

_EXCLUDED = {
    "script",
    "style",
    "noscript",
    "svg",
    "form",
    "template",
    "nav",
    "aside",
    "footer",
    "header",
}
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_TRACKING = {"fbclid", "gclid", "msclkid", "yclid"}
_MAX_HTML_CHARS = 200_000
_MAX_DEPTH = 64
_MAX_URL_CHARS = 2_048


@dataclass(frozen=True)
class SourcePolicy:
    start_url: str
    allowed_hosts: tuple[str, ...]
    allowed_path_prefixes: tuple[str, ...]
    max_links: int = 100
    max_text_chars: int = 20_000
    max_pages: int = 3
    max_depth: int = 2
    max_articles: int = 3

    def __post_init__(self) -> None:
        if not self.allowed_hosts or not self.allowed_path_prefixes:
            raise ValueError("Allowed hosts and paths are required")
        if any(host != host.lower() or not _public_host(host) for host in self.allowed_hosts):
            raise ValueError("Allowed hosts must be public DNS names in lowercase")
        if any(
            not path.startswith("/") or "?" in path or "#" in path
            for path in self.allowed_path_prefixes
        ):
            raise ValueError("Allowed paths must be absolute path prefixes")
        if (
            not 1 <= self.max_links <= 1_000
            or not 1 <= self.max_text_chars <= 100_000
            or not 1 <= self.max_pages <= 20
            or not 0 <= self.max_depth <= 5
            or not 1 <= self.max_articles <= 100
        ):
            raise ValueError("Page bounds are out of range")
        if canonical_url(self.start_url, self) is None:
            raise ValueError("Start URL is outside the allowed source")


@dataclass(frozen=True)
class BoardLink:
    title: str
    url: str


@dataclass(frozen=True)
class BoardPage:
    text: str
    links: tuple[BoardLink, ...]


def _public_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return (
            "." in host
            and not host.endswith((".local", ".localhost", ".internal"))
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in host.split(".")
            )
        )
    return False


def _allowed_path(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(
        path.startswith(prefix)
        if prefix.endswith("/")
        else path == prefix or path.startswith(prefix + "/")
        for prefix in prefixes
    )


def canonical_url(url: str, policy: SourcePolicy, *, base_url: str | None = None) -> str | None:
    if (
        not url
        or len(url) > _MAX_URL_CHARS
        or any(ord(char) < 32 or ord(char) == 127 for char in url)
    ):
        return None
    try:
        resolved = urljoin(base_url, url) if base_url else url
        parts = urlsplit(resolved)
        host = parts.hostname
        if (
            parts.scheme != "https"
            or host not in policy.allowed_hosts
            or parts.username is not None
            or parts.password is not None
            or parts.port is not None
            or "\\" in parts.path
            or re.search(r"%2f|%5c", parts.path, re.IGNORECASE)
        ):
            return None
        path = unquote(parts.path, errors="strict")
        if (
            re.search(r"%2e|%2f|%5c", path, re.IGNORECASE)
            or any(segment in {".", ".."} for segment in path.split("/"))
            or not _allowed_path(path, policy.allowed_path_prefixes)
        ):
            return None
        query = sorted(
            (
                (key, value)
                for key, value in parse_qsl(parts.query, keep_blank_values=True, errors="strict")
                if not key.lower().startswith("utm_") and key.lower() not in _TRACKING
            ),
            key=lambda item: item[0],
        )
        canonical = urlunsplit(("https", host, parts.path or "/", urlencode(query), ""))
        return canonical if len(canonical) <= _MAX_URL_CHARS else None
    except ValueError, UnicodeError:
        return None


def article_id(url: str, policy: SourcePolicy, *, source_id: str | None = None) -> str:
    canonical = canonical_url(url, policy)
    if canonical is None:
        raise ValueError("Article URL is outside the allowed source")
    if source_id is not None:
        if not source_id.strip():
            raise ValueError("Source ID must not be empty")
        return source_id.strip()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _BoardParser(HTMLParser):
    def __init__(self, policy: SourcePolicy) -> None:
        super().__init__(convert_charrefs=True)
        self.policy = policy
        self.stack: list[tuple[str, bool, int | None]] = []
        self.chunks: list[str] = []
        self.anchors: list[tuple[str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.stack) >= _MAX_DEPTH:
            raise ValueError("HTML nesting exceeds limit")
        attributes = dict(attrs)
        parent_hidden = self.stack[-1][1] if self.stack else False
        style = re.sub(r"\s+", "", attributes.get("style") or "").lower()
        hidden = (
            parent_hidden
            or tag in _EXCLUDED
            or "hidden" in attributes
            or (attributes.get("aria-hidden") or "").lower() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        )
        anchor = self.stack[-1][2] if self.stack else None
        if tag == "a" and not hidden and len(self.anchors) < self.policy.max_links:
            href = attributes.get("href")
            if href:
                anchor = len(self.anchors)
                self.anchors.append((href, []))
        if tag not in _VOID:
            self.stack.append((tag, hidden, anchor))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1][1]:
            return
        self.chunks.append(data)
        if self.stack and self.stack[-1][2] is not None:
            self.anchors[self.stack[-1][2]][1].append(data)


def parse_board(html: str, page_url: str, policy: SourcePolicy) -> BoardPage:
    if len(html) > _MAX_HTML_CHARS:
        raise ValueError("HTML exceeds limit")
    base = canonical_url(page_url, policy)
    if base is None:
        raise ValueError("Page URL is outside the allowed source")
    parser = _BoardParser(policy)
    parser.feed(html)
    parser.close()
    text = re.sub(r"\s+", " ", " ".join(parser.chunks)).strip()[: policy.max_text_chars]
    links: list[BoardLink] = []
    seen: set[str] = set()
    for href, chunks in parser.anchors:
        title = re.sub(r"\s+", " ", " ".join(chunks)).strip()
        url = canonical_url(href, policy, base_url=base)
        if title and url and url not in seen:
            seen.add(url)
            links.append(BoardLink(title[:500], url))
    return BoardPage(text, tuple(links))
