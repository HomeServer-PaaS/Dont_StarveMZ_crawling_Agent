from __future__ import annotations

import math
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx

from crawler.models import Candidate

SOURCE_CODE = "KOREA_POLICY_NEWS"
ARTICLE_ID = "148970791"
ARTICLE_URL = f"https://www.korea.kr/news/policyNewsView.do?newsId={ARTICLE_ID}"
_USER_AGENT = "DontStarveMZ-Crawling-Agent/0.1"
_MAX_PAGE_BYTES = 5_000_000
_VOID_TAGS = {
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
_BLOCK_TAGS = {
    "address",
    "article",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "h1",
    "h2",
    "h3",
    "h4",
    "li",
    "ol",
    "p",
    "section",
    "tr",
    "ul",
}
_EXCLUDED_TAGS = {
    "audio",
    "embed",
    "figure",
    "iframe",
    "img",
    "noscript",
    "object",
    "picture",
    "script",
    "source",
    "style",
    "svg",
    "track",
    "video",
}
_EXCLUDED_CLASSES = {"imageWrap"}


class KoreaPolicyNewsError(RuntimeError):
    pass


class _HtmlNode:
    def __init__(self, tag: str, attributes: dict[str, str]) -> None:
        self.tag = tag
        self.attributes = attributes
        self.children: list[_HtmlNode | str] = []

    def has_class(self, class_name: str) -> bool:
        return class_name in self.attributes.get("class", "").split()

    def descendants(
        self,
        *,
        tag: str | None = None,
        class_name: str | None = None,
    ) -> Iterator[_HtmlNode]:
        for child in self.children:
            if not isinstance(child, _HtmlNode) or child._is_excluded():
                continue
            if (tag is None or child.tag == tag) and (
                class_name is None or child.has_class(class_name)
            ):
                yield child
            yield from child.descendants(tag=tag, class_name=class_name)

    def text(self) -> str:
        pieces: list[str] = []
        self._append_text(pieces)
        lines = [re.sub(r"\s+", " ", line).strip() for line in "".join(pieces).splitlines()]
        return "\n".join(line for line in lines if line)

    def _append_text(self, pieces: list[str]) -> None:
        for child in self.children:
            if isinstance(child, str):
                pieces.append(child)
                continue
            if child._is_excluded():
                continue
            if child.tag in _BLOCK_TAGS:
                pieces.append("\n")
            child._append_text(pieces)
            if child.tag in _BLOCK_TAGS:
                pieces.append("\n")

    def _is_excluded(self) -> bool:
        return self.tag in _EXCLUDED_TAGS or any(
            self.has_class(class_name) for class_name in _EXCLUDED_CLASSES
        )


class _HtmlTreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _HtmlNode("document", {})
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _HtmlNode(tag, {key: value or "" for key, value in attrs})
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._stack[-1].children.append(_HtmlNode(tag, {key: value or "" for key, value in attrs}))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def _find_one(root: _HtmlNode, *, tag: str, class_name: str) -> _HtmlNode:
    node = next(root.descendants(tag=tag, class_name=class_name), None)
    if node is None:
        raise KoreaPolicyNewsError("Korea.kr article structure is not recognized")
    return node


def _parse_article(html: str) -> Candidate:
    parser = _HtmlTreeParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        raise KoreaPolicyNewsError("Korea.kr article HTML could not be parsed") from None

    canonical_url = next(
        (
            node.attributes.get("href", "")
            for node in parser.root.descendants(tag="link")
            if "canonical" in node.attributes.get("rel", "").split()
        ),
        "",
    )
    parsed_url = urlsplit(canonical_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "www.korea.kr"
        or parsed_url.path != "/news/policyNewsView.do"
        or parse_qs(parsed_url.query).get("newsId") != [ARTICLE_ID]
    ):
        raise KoreaPolicyNewsError("Korea.kr article canonical URL did not match the approved page")

    title_box = _find_one(parser.root, tag="div", class_name="view_title")
    title_node = next(title_box.descendants(tag="h1"), None)
    body_node = _find_one(parser.root, tag="div", class_name="view_cont")
    article_head = _find_one(parser.root, tag="div", class_name="article_head")
    license_node = _find_one(parser.root, tag="div", class_name="kogl_wrap")

    title = title_node.text() if title_node is not None else ""
    article_head_text = article_head.text()
    license_text = license_node.text()
    date_match = re.search(r"(?<!\d)(\d{4})\.(\d{2})\.(\d{2})(?!\d)", article_head_text)
    paragraphs = [node.text() for node in body_node.descendants(tag="p") if node.text()]
    paragraphs = [
        paragraph
        for paragraph in paragraphs
        if not paragraph.lstrip().startswith("문의:") and "@" not in paragraph
    ]
    body_text = "\n".join(paragraphs)

    if not title or not body_text or date_match is None or len(paragraphs) < 2:
        raise KoreaPolicyNewsError("Korea.kr article is missing required text fields")
    if "공공누리 제1유형" not in license_text or "텍스트에 한하여" not in license_text:
        raise KoreaPolicyNewsError("Korea.kr article text license could not be verified")
    if "2027" not in title and "2027" not in body_text:
        raise KoreaPolicyNewsError("Korea.kr article no longer describes the verified 2027 plan")

    published_date = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}"
    publisher_match = re.search(r"\d{4}\.\d{2}\.\d{2}\s+([^\n]+)", article_head_text)
    article_publisher = (
        publisher_match.group(1).strip() if publisher_match else "대한민국 정책브리핑"
    )
    summary = " ".join(paragraphs[:2])
    plan_note = (
        "이 기사는 2027년 정책 계획을 소개하며, "
        "개별 사업의 현재 신청 가능 여부를 안내하지 않습니다."
    )
    attribution = (
        f"출처: 대한민국 정책브리핑, {canonical_url}\n"
        "이용조건: 공공누리 제1유형(출처표시), 텍스트만 사용; 이미지·영상 제외"
    )
    posting_body = (
        f"게시일: {published_date}\n발행: {article_publisher}\n\n"
        f"{body_text}\n\n{plan_note}\n\n{attribution}"
    )
    return Candidate.model_validate(
        {
            "sourceCode": SOURCE_CODE,
            "sourceItemId": ARTICLE_ID,
            "sourceUrl": canonical_url,
            "sourcePublishedAt": None,
            "sourceUpdatedAt": None,
            "collectedAt": datetime.now(UTC).isoformat(),
            "facts": {
                "contentKind": "POLICY_NEWS_PLAN",
                "sourcePublisher": "대한민국 정책브리핑",
                "articlePublisher": article_publisher,
                "articleTitle": title,
                "sourcePublishedDate": published_date,
                "policyTargetYear": 2027,
                "license": {
                    "name": "Korea Open Government License Type 1",
                    "scope": "text only",
                    "attributionRequired": True,
                },
                "posting": {
                    "title": title,
                    "category": "국가 청년 지원 계획",
                    "summary": summary,
                    "body": posting_body,
                },
            },
        }
    )


class KoreaPolicyNewsSource:
    code = SOURCE_CODE

    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def fetch(self) -> list[Candidate]:
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self._timeout_seconds),
                follow_redirects=False,
                transport=self._transport,
                headers={
                    "Accept": "text/html",
                    "User-Agent": _USER_AGENT,
                },
            ) as client:
                response = client.get(ARTICLE_URL)
        except httpx.RequestError:
            raise KoreaPolicyNewsError("Korea.kr policy page request failed") from None

        if response.status_code != 200:
            raise KoreaPolicyNewsError(f"Korea.kr policy page returned HTTP {response.status_code}")
        if len(response.content) > _MAX_PAGE_BYTES:
            raise KoreaPolicyNewsError("Korea.kr policy page exceeded the size limit")
        if "text/html" not in response.headers.get("content-type", "").lower():
            raise KoreaPolicyNewsError("Korea.kr policy page was not HTML")

        return [_parse_article(response.text)]
