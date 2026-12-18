import json

import pytest

from crawler.sources.static_board import BoardLink, BoardPage, SourcePolicy, parse_board
from crawler.sources.static_flow import (
    discover_fixtures,
    selection_input,
    validate_selection,
)


@pytest.fixture
def policy() -> SourcePolicy:
    return SourcePolicy(
        start_url="https://benefits.example.org/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
        max_pages=3,
        max_depth=2,
        max_articles=2,
    )


def _board(page: int) -> str:
    return (
        '<a href="/article/1?utm_source=list">첫 글</a>'
        '<a href="/article/2">둘째 글</a>'
        f'<a href="/board?page={page + 1}">다음 페이지</a>'
        '<a href="https://evil.example.org/article/999">외부 글</a>'
    )


def test_selection_input_and_validated_indices(policy: SourcePolicy) -> None:
    page = parse_board(_board(1), policy.start_url, policy)
    payload = json.loads(selection_input(page))
    assert payload["links"][0] == {
        "index": 0,
        "title": "첫 글",
        "url": "https://benefits.example.org/article/1",
    }
    assert len(payload["links"]) == 3
    selected = validate_selection(
        {"article_indices": [0, 1], "next_page_indices": [2]}, page, policy
    )
    assert selected.article_urls == (
        "https://benefits.example.org/article/1",
        "https://benefits.example.org/article/2",
    )
    assert selected.next_page_urls == ("https://benefits.example.org/board?page=2",)


@pytest.mark.parametrize(
    "decision",
    [
        {"article_indices": [3], "next_page_indices": []},
        {"article_indices": [-1], "next_page_indices": []},
        {"article_indices": [True], "next_page_indices": []},
        {"article_indices": ["0"], "next_page_indices": []},
        {"article_indices": [0, 0], "next_page_indices": []},
        {"article_indices": [0], "next_page_indices": [0]},
        {"article_indices": [0, 1, 2], "next_page_indices": []},
        {"article_indices": [], "next_page_indices": [0, 1, 2, 0]},
        {"article_indices": [], "next_page_indices": [], "url": "https://evil.org"},
        {"article_urls": ["https://evil.org"], "next_page_indices": []},
        [0],
    ],
)
def test_selection_rejects_fabrication_and_invalid_roles(
    decision: object, policy: SourcePolicy
) -> None:
    page = parse_board(_board(1), policy.start_url, policy)
    with pytest.raises(ValueError):
        validate_selection(decision, page, policy)


def test_selection_rechecks_forged_page(policy: SourcePolicy) -> None:
    forged = BoardPage("", (BoardLink("사칭", "https://evil.org/article/1"),))
    with pytest.raises(ValueError):
        validate_selection({"article_indices": [0], "next_page_indices": []}, forged, policy)


def test_fixture_walk_deduplicates_and_bounds_pages_articles(policy: SourcePolicy) -> None:
    root = policy.start_url
    second = root + "?page=2"
    third = root + "?page=3"
    article_1 = "https://benefits.example.org/article/1"
    article_2 = "https://benefits.example.org/article/2"
    pages = {root: _board(1), second: _board(2), third: _board(3)}
    decisions = {
        root: {"article_indices": [0], "next_page_indices": [2]},
        second: {"article_indices": [0, 1], "next_page_indices": [2]},
        third: {"article_indices": [1], "next_page_indices": []},
    }
    articles = {
        article_1: "<main>청년 주거 지원 <script>공격</script></main>",
        article_2: "<article>통신비 할인</article>",
    }
    result = discover_fixtures(policy, pages, decisions, articles, {article_1: " 10 "})
    assert result.page_urls == (root, second, third)
    assert len(result.articles) == 2
    assert result.articles[0].item_id == "10"
    assert "공격" not in result.articles[0].body
    assert result.articles[1].body == "통신비 할인"
    assert len(result.articles[1].item_id) == 64


def test_fixture_walk_respects_depth_and_page_limit(policy: SourcePolicy) -> None:
    root = policy.start_url
    second = root + "?page=2"
    third = root + "?page=3"
    pages = {root: _board(1), second: _board(2), third: _board(3)}
    choices = {url: {"article_indices": [], "next_page_indices": [2]} for url in pages}
    depth_zero = SourcePolicy(root, policy.allowed_hosts, policy.allowed_path_prefixes, max_depth=0)
    assert discover_fixtures(depth_zero, pages, choices, {}).page_urls == (root,)
    depth_one = SourcePolicy(root, policy.allowed_hosts, policy.allowed_path_prefixes, max_depth=1)
    assert discover_fixtures(depth_one, pages, choices, {}).page_urls == (root, second)
    page_one = SourcePolicy(root, policy.allowed_hosts, policy.allowed_path_prefixes, max_pages=1)
    assert discover_fixtures(page_one, pages, choices, {}).page_urls == (root,)


def test_fixture_walk_rejects_missing_html_and_duplicate_ids(policy: SourcePolicy) -> None:
    root = policy.start_url
    article_1 = "https://benefits.example.org/article/1"
    article_2 = "https://benefits.example.org/article/2"
    choice = {root: {"article_indices": [0, 1], "next_page_indices": []}}
    with pytest.raises(ValueError, match="Missing board"):
        discover_fixtures(policy, {}, choice, {})
    with pytest.raises(ValueError, match="Missing article"):
        discover_fixtures(policy, {root: _board(1)}, choice, {})
    with pytest.raises(ValueError, match="shared"):
        discover_fixtures(
            policy,
            {root: _board(1)},
            choice,
            {article_1: "first", article_2: "second"},
            {article_1: "same", article_2: "same"},
        )


def test_fixture_walk_never_requests_unselected_or_unbounded_pages(policy: SourcePolicy) -> None:
    root = policy.start_url
    second = root + "?page=2"
    pages = {
        root: _board(1),
        second: '<a href="/board">되돌아가기</a>',
    }
    choices = {
        root: {"article_indices": [], "next_page_indices": [2]},
        second: {"article_indices": [], "next_page_indices": [0]},
    }
    assert discover_fixtures(policy, pages, choices, {}).page_urls == (root, second)
