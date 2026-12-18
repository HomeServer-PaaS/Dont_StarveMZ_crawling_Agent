import hashlib

import pytest

from crawler.sources.static_board import SourcePolicy, article_id, canonical_url, parse_board


@pytest.fixture
def policy() -> SourcePolicy:
    return SourcePolicy(
        start_url="https://benefits.example.org/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
    )


def test_static_text_and_links_exclude_non_content_and_hidden_elements(
    policy: SourcePolicy,
) -> None:
    html = """
    <main><h1>청년 정책</h1>
      <a href="/article/42?no=42&utm_source=mail#details">청년 <b>지원</b></a>
      <a href="/article/42?utm_source=web&no=42">중복 글</a>
      <a href="/board?page=2">다음 페이지</a>
      <a href="https://another.example.org/article/1">외부 링크</a>
      <a href="/articles/1">다른 경로</a>
      <script><a href="/article/99">가짜 글</a></script>
      <nav><a href="/article/88">메뉴</a></nav>
      <form><a href="/article/77">양식</a></form>
      <p hidden>숨김</p><p aria-hidden="true">숨김2</p>
      <span style="display: none">숨김3</span>
    </main>
    """
    page = parse_board(html, policy.start_url, policy)
    assert "청년 정책" in page.text
    assert "가짜 글" not in page.text
    assert "숨김" not in page.text
    assert [(link.title, link.url) for link in page.links] == [
        ("청년 지원", "https://benefits.example.org/article/42?no=42"),
        ("다음 페이지", "https://benefits.example.org/board?page=2"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://benefits.example.org/article/1",
        "https://benefits.example.org.evil.org/article/1",
        "https://evil.org@benefits.example.org/article/1",
        "https://benefits.example.org:443/article/1",
        "https://benefits.example.org/articles/1",
        "https://benefits.example.org/article/../board",
        "https://benefits.example.org/article/%2e%2e/board",
        "https://benefits.example.org/article/%2f%2fevil.org",
        "https://benefits.example.org/article/%252e%252e/board",
        "https://benefits.example.org/article/\\evil.org",
        "javascript:alert(1)",
        "https://benefits.example.org/article/1\nInjected: yes",
    ],
)
def test_canonical_url_rejects_untrusted_targets(url: str, policy: SourcePolicy) -> None:
    assert canonical_url(url, policy) is None


def test_identity_query_is_preserved_but_tracking_is_removed(policy: SourcePolicy) -> None:
    first = canonical_url(
        "https://benefits.example.org/article/42?utm_campaign=a&no=42&id=money&fbclid=x#part",
        policy,
    )
    second = canonical_url(
        "https://benefits.example.org/article/42?id=money&no=42&utm_campaign=b", policy
    )
    assert first == second == "https://benefits.example.org/article/42?id=money&no=42"
    assert canonical_url("/article/42", policy, base_url=policy.start_url) == (
        "https://benefits.example.org/article/42"
    )
    assert canonical_url("//evil.org/article/42", policy, base_url=policy.start_url) is None
    assert canonical_url("/article/42?no=1&no=2", policy, base_url=policy.start_url) != (
        canonical_url("/article/42?no=2&no=1", policy, base_url=policy.start_url)
    )


def test_article_id_uses_source_id_first_and_hashes_only_without_one(policy: SourcePolicy) -> None:
    url = "https://benefits.example.org/article/42?no=42&utm_source=a"
    assert article_id(url, policy, source_id=" 42 ") == "42"
    expected = hashlib.sha256(b"https://benefits.example.org/article/42?no=42").hexdigest()
    assert article_id(url, policy) == expected
    assert article_id(url.replace("utm_source=a", "utm_source=b"), policy) == expected
    with pytest.raises(ValueError):
        article_id("https://evil.org/article/42", policy)
    with pytest.raises(ValueError):
        article_id(url, policy, source_id=" ")


def test_page_policy_and_bounds_are_enforced(policy: SourcePolicy) -> None:
    with pytest.raises(ValueError):
        SourcePolicy("https://localhost/board", ("localhost",), ("/board",))
    with pytest.raises(ValueError):
        SourcePolicy(
            "https://benefits.example.org/board", ("benefits.example.org",), ("/article/",)
        )
    with pytest.raises(ValueError):
        SourcePolicy(
            policy.start_url, policy.allowed_hosts, policy.allowed_path_prefixes, max_pages=0
        )
    with pytest.raises(ValueError):
        SourcePolicy(
            policy.start_url, policy.allowed_hosts, policy.allowed_path_prefixes, max_depth=6
        )
    with pytest.raises(ValueError):
        SourcePolicy(
            policy.start_url, policy.allowed_hosts, policy.allowed_path_prefixes, max_articles=0
        )
    with pytest.raises(ValueError):
        parse_board("<p>hello</p>", "https://evil.org/board", policy)
    with pytest.raises(ValueError):
        parse_board("x" * 200_001, policy.start_url, policy)
    with pytest.raises(ValueError):
        parse_board("<div>" * 65, policy.start_url, policy)
    small = SourcePolicy(policy.start_url, policy.allowed_hosts, policy.allowed_path_prefixes, 1, 5)
    page = parse_board(
        '<a href="/article/1">first</a><a href="/article/2">second</a>',
        small.start_url,
        small,
    )
    assert page.text == "first"
    assert [link.title for link in page.links] == ["first"]
