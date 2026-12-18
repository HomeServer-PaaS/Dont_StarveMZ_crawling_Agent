from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass

from crawler.sources.static_board import (
    BoardPage,
    SourcePolicy,
    article_id,
    canonical_url,
    parse_board,
)


@dataclass(frozen=True)
class LinkSelection:
    article_urls: tuple[str, ...]
    next_page_urls: tuple[str, ...]


@dataclass(frozen=True)
class OfflineArticle:
    title: str
    url: str
    item_id: str
    body: str


@dataclass(frozen=True)
class OfflineDiscovery:
    page_urls: tuple[str, ...]
    articles: tuple[OfflineArticle, ...]


def selection_input(page: BoardPage) -> str:
    return json.dumps(
        {
            "text": page.text,
            "links": [
                {"index": index, "title": link.title, "url": link.url}
                for index, link in enumerate(page.links)
            ],
        },
        ensure_ascii=False,
    )


def validate_selection(value: object, page: BoardPage, policy: SourcePolicy) -> LinkSelection:
    if not isinstance(value, dict) or set(value) != {"article_indices", "next_page_indices"}:
        raise ValueError("Link selection must contain article and next-page indices")
    article_indices, page_indices = value["article_indices"], value["next_page_indices"]
    if (
        not isinstance(article_indices, list)
        or not isinstance(page_indices, list)
        or len(article_indices) > policy.max_articles
        or len(page_indices) > policy.max_pages
        or any(
            type(index) is not int or not 0 <= index < len(page.links)
            for index in article_indices + page_indices
        )
        or len(set(article_indices + page_indices)) != len(article_indices) + len(page_indices)
    ):
        raise ValueError("Link selection has invalid, duplicate or excessive indices")
    selected = [page.links[index].url for index in article_indices + page_indices]
    if any(canonical_url(url, policy) != url for url in selected):
        raise ValueError("Selected link is outside the allowed source")
    return LinkSelection(
        tuple(page.links[index].url for index in article_indices),
        tuple(page.links[index].url for index in page_indices),
    )


def discover_fixtures(
    policy: SourcePolicy,
    board_html: Mapping[str, str],
    selections: Mapping[str, object],
    article_html: Mapping[str, str],
    source_ids: Mapping[str, str] | None = None,
) -> OfflineDiscovery:
    start = canonical_url(policy.start_url, policy)
    if start is None:
        raise ValueError("Start URL is outside the allowed source")
    queue = deque([(start, 0)])
    enqueued = {start}
    page_urls: list[str] = []
    articles: list[OfflineArticle] = []
    article_urls: set[str] = set()
    ids: dict[str, str] = {}

    while queue and len(page_urls) < policy.max_pages:
        url, depth = queue.popleft()
        if url not in board_html or url not in selections:
            raise ValueError("Missing board HTML or selection fixture")
        page = parse_board(board_html[url], url, policy)
        selection = validate_selection(selections[url], page, policy)
        page_urls.append(url)
        titles = {link.url: link.title for link in page.links}

        for article_url in selection.article_urls:
            if article_url in article_urls:
                continue
            if len(articles) >= policy.max_articles:
                break
            if article_url not in article_html:
                raise ValueError("Missing article HTML fixture")
            body = parse_board(article_html[article_url], article_url, policy).text
            if not body:
                raise ValueError("Article text is empty")
            item_id = article_id(
                article_url,
                policy,
                source_id=source_ids.get(article_url) if source_ids else None,
            )
            if item_id in ids and ids[item_id] != article_url:
                raise ValueError("Source ID is shared by different article URLs")
            ids[item_id] = article_url
            article_urls.add(article_url)
            articles.append(OfflineArticle(titles[article_url], article_url, item_id, body))

        if depth < policy.max_depth:
            for next_url in selection.next_page_urls:
                if next_url not in enqueued and len(enqueued) < policy.max_pages:
                    enqueued.add(next_url)
                    queue.append((next_url, depth + 1))

    return OfflineDiscovery(tuple(page_urls), tuple(articles))
