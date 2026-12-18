from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, urljoin, urlsplit, urlunsplit

import httpx

BANKSALAD_TOPIC = (
    "https://www.banksalad.com/articles/personal-finances/"
    "%EC%B2%AD%EB%85%84%EC%A7%80%EC%9B%90%20%EC%A0%95%EC%B1%85%20%7C%20"
    "%EC%A0%95%EB%B6%80%EC%A7%80%EC%9B%90%EA%B8%88"
)
WELFAREHELLO_LIST = "https://www.welfarehello.com/search?category=policy"
PPOMPPU_LIST = "https://www.ppomppu.co.kr/zboard/zboard.php?id=money"
MAX_BYTES = 5_000_000


class SourceAccessError(RuntimeError):
    def __init__(self, source: str, status: int) -> None:
        super().__init__(f"{source} returned HTTP {status}")
        self.status = status


@dataclass(frozen=True)
class Listing:
    source_code: str
    item_id: str
    title: str
    url: str
    published_at: str | None = None
    updated_at: str | None = None


class Node:
    def __init__(self, tag: str, attrs: dict[str, str], parent: Node | None = None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[Node | str] = []

    def find(self, tag: str | None = None, **attrs: str):
        for child in self.children:
            if not isinstance(child, Node):
                continue
            if (tag is None or child.tag == tag) and all(
                value in child.attrs.get(key, "").split()
                if key == "class"
                else child.attrs.get(key) == value
                for key, value in attrs.items()
            ):
                yield child
            yield from child.find(tag, **attrs)

    def text(self) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in {"script", "style", "noscript", "svg", "img", "form"}:
                parts.append(child.text())
        return re.sub(r"\s+", " ", " ".join(parts)).strip()


class Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, dict((key, value or "") for key, value in attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in {"br", "hr", "img", "input", "meta", "link", "source", "wbr"}:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def parse_html(html: str) -> Node:
    parser = Tree()
    parser.feed(html)
    parser.close()
    return parser.root


def get_html(client: httpx.Client, url: str, source: str) -> str:
    try:
        response = client.get(url)
    except httpx.RequestError as exc:
        raise SourceAccessError(source, 0) from exc
    if response.status_code != 200:
        raise SourceAccessError(source, response.status_code)
    if (
        len(response.content) > MAX_BYTES
        or "text/html" not in response.headers.get("content-type", "").lower()
    ):
        raise ValueError(f"{source} response is not a bounded HTML page")
    if source == "PPOMPPU":
        response.encoding = "euc-kr"
    return response.text


def _trusted_url(url: str, host: str, prefix: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == host
        and parsed.username is None
        and parsed.password is None
        and parsed.port is None
        and parsed.path.startswith(prefix)
    )


def banksalad_list(html: str) -> list[Listing]:
    root = parse_html(html)
    script = next(root.find("script", id="__NEXT_DATA__"), None)
    if script is None:
        raise ValueError("Banksalad list JSON is missing")
    raw = "".join(child for child in script.children if isinstance(child, str))
    state = json.loads(raw)["props"]["pageProps"]["dehydratedState"]["queries"]
    records = next(
        (
            query["state"]["data"]["data"]
            for query in state
            if isinstance(query.get("state", {}).get("data"), dict)
            and isinstance(query["state"]["data"].get("data"), list)
            and any("/articles" in str(part) for part in query.get("queryKey", []))
        ),
        None,
    )
    if records is None:
        raise ValueError("Banksalad article list is missing")
    result = []
    for item in records:
        item_id, slug, title = str(item.get("id", "")), item.get("slug"), item.get("title")
        if item_id.isdecimal() and isinstance(slug, str) and isinstance(title, str):
            url = f"https://www.banksalad.com/articles/{quote(slug, safe='')}"
            result.append(
                Listing("BANKSALAD", item_id, title.strip(), url, updated_at=item.get("updatedAt"))
            )
    return result


def welfarehello_list(html: str) -> list[Listing]:
    root = parse_html(html)
    result = []
    for anchor in root.find("a"):
        href = anchor.attrs.get("href", "")
        title_node = next(anchor.find("h3"), None)
        if title_node is None or not href.startswith("/policy/"):
            continue
        url = urljoin("https://www.welfarehello.com", href)
        match = re.search(r"--([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?$", urlsplit(url).path)
        if match and _trusted_url(url, "www.welfarehello.com", "/policy/"):
            result.append(Listing("WELFAREHELLO", match.group(1), title_node.text(), url))
    return result


def ppomppu_list(html: str) -> list[Listing]:
    root = parse_html(html)
    result = []
    for row in root.find("tr", **{"class": "baseList"}):
        anchor = next(row.find("a", **{"class": "baseList-title"}), None)
        if anchor is None:
            continue
        url = urljoin(PPOMPPU_LIST, anchor.attrs.get("href", ""))
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        if not _trusted_url(url, "www.ppomppu.co.kr", "/zboard/view.php"):
            continue
        item_id = query.get("no", [""])[0]
        if query.get("id") != ["money"] or not item_id.isdecimal():
            continue
        canonical = urlunsplit(
            ("https", "www.ppomppu.co.kr", parsed.path, f"id=money&no={item_id}", "")
        )
        result.append(Listing("PPOMPPU", item_id, anchor.text(), canonical))
    return result


SOURCES = {
    "BANKSALAD": (BANKSALAD_TOPIC, banksalad_list),
    "WELFAREHELLO": (WELFAREHELLO_LIST, welfarehello_list),
    "PPOMPPU": (PPOMPPU_LIST, ppomppu_list),
}


def discover(client: httpx.Client, codes: tuple[str, ...] = ("BANKSALAD",)) -> list[Listing]:
    items: list[Listing] = []
    for code in codes:
        url, parser = SOURCES[code]
        try:
            items.extend(parser(get_html(client, url, code)))
        except SourceAccessError as exc:
            if exc.status in {403, 429}:
                raise
        except ValueError, KeyError, TypeError:
            continue
    return items


def detail(client: httpx.Client, listing: Listing, *, allow_title_change: bool = False) -> str:
    hosts = {
        "BANKSALAD": ("www.banksalad.com", "/articles/"),
        "WELFAREHELLO": ("www.welfarehello.com", "/policy/"),
        "PPOMPPU": ("www.ppomppu.co.kr", "/zboard/view.php"),
    }
    host, prefix = hosts[listing.source_code]
    if not _trusted_url(listing.url, host, prefix):
        raise ValueError("Detail URL is outside source")
    root = parse_html(get_html(client, listing.url, listing.source_code))
    if listing.source_code == "BANKSALAD":
        script = next(root.find("script", id="__NEXT_DATA__"), None)
        if script is None:
            raise ValueError("Banksalad article data is missing")
        raw = "".join(child for child in script.children if isinstance(child, str))
        article = json.loads(raw)["props"]["pageProps"]["article"]
        if str(article.get("id")) != listing.item_id or (
            not allow_title_change and str(article.get("title", "")).strip() != listing.title
        ):
            raise ValueError("Banksalad article does not match its list item")
        body = article.get("mainContent")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("Banksalad article body is missing")
        text = parse_html(body).text()
        if not text:
            raise ValueError("Banksalad article body is empty")
        return text
    if listing.source_code == "WELFAREHELLO":
        node = next(root.find("article"), None)
        if node is None:
            node = next(root.find("main"), None)
    else:
        node = next(root.find("td", **{"class": "board-contents"}), None)
    if node is None or not node.text():
        raise ValueError("Detail body is missing")
    return node.text()
