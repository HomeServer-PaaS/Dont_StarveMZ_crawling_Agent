import json

import httpx
import pytest

from crawler.private_run import category_of, prepare, select
from crawler.sources.private_sites import (
    Listing,
    SourceAccessError,
    banksalad_list,
    detail,
    discover,
    ppomppu_list,
    welfarehello_list,
)


def test_banksalad_extracts_ids_and_matching_article_body() -> None:
    list_data = {
        "props": {
            "pageProps": {
                "dehydratedState": {
                    "queries": [
                        {
                            "queryKey": ["/articles", {"tagId": 63}],
                            "state": {
                                "data": {
                                    "data": [
                                        {
                                            "id": 119,
                                            "slug": "청년내일저축계좌",
                                            "title": "청년내일저축계좌",
                                        }
                                    ]
                                }
                            },
                        }
                    ]
                }
            }
        }
    }
    page = '<script id="__NEXT_DATA__">' + json.dumps(list_data) + "</script>"
    item = banksalad_list(page)[0]
    article = {
        "props": {
            "pageProps": {
                "article": {
                    "id": 119,
                    "title": "  청년내일저축계좌",
                    "mainContent": "<p>조건에 따라 최대 100만원을 지원합니다.</p>",
                }
            }
        }
    }

    def respond(request):
        return httpx.Response(
            200,
            text='<script id="__NEXT_DATA__">' + json.dumps(article) + "</script>",
            headers={"content-type": "text/html"},
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert item.item_id == "119"
        assert "100만원" in detail(client, item)


def test_welfarehello_requires_stable_uuid_and_policy_title() -> None:
    html = (
        '<a href="/policy/청년-사업--02d5149f-7377-43dc-8c05-411600dfcd0d">'
        '<h3>청년 지원</h3></a><a href="/policy/other"><h3>기타</h3></a>'
    )
    items = welfarehello_list(html)
    assert len(items) == 1
    assert items[0].item_id == "02d5149f-7377-43dc-8c05-411600dfcd0d"


def test_ppomppu_keeps_only_public_money_threads() -> None:
    html = (
        '<tr class="baseList"><a class="baseList-title" '
        'href="view.php?id=money&page=1&no=550610">청년 통신비 할인</a></tr>'
    )
    items = ppomppu_list(html)
    assert len(items) == 1
    assert items[0].url.endswith("view.php?id=money&no=550610")


def test_restricted_source_does_not_get_silently_skipped() -> None:
    def respond(request):
        return httpx.Response(403, text="blocked", headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(SourceAccessError) as error:
            discover(client, codes=("PPOMPPU",))
    assert error.value.status == 403


def test_gms_falls_back_if_response_contains_unlisted_id(monkeypatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    items = [
        Listing("BANKSALAD", str(i), "청년 지원", f"https://www.banksalad.com/articles/{i}")
        for i in range(4)
    ]

    def respond(request):
        return httpx.Response(
            200,
            json={
                "output_text": json.dumps(
                    {"selected_ids": ["unlisted"], "reasons": {"unlisted": "benefit"}}
                )
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert [x.item_id for x in select(items, client)] == ["0", "1", "2"]


def test_loan_template_requires_target_rate_and_limit() -> None:
    item = Listing(
        "BANKSALAD",
        "293",
        "2026 청년 주거자금 지원 조건",
        "https://www.banksalad.com/articles/abc",
    )
    assert category_of("일반 생활용품 특가") is None
    assert prepare(item, "기본금리는 연 2.2~3.3%입니다. " * 4) is None
    body = (
        "만 19~34세 무주택 청년 세대주를 위한 대출입니다. "
        "기본금리는 연 2.2~3.3%입니다. "
        "대출한도는 보증금의 80%와 1.5억원 중 적은 금액이에요."
    )
    candidate = prepare(item, body)
    assert candidate is not None
    assert candidate.facts["posting"]["category"] == "청년지원"
    assert candidate.facts["loanLimit"] == {"depositPercent": 80, "maxEokWon": "1.5"}
    assert "1.5억 원" in candidate.facts["posting"]["summary"]
    assert "출처:" in candidate.facts["posting"]["body"]
    changed = prepare(item, body.replace("1.5억원", "2억원"))
    assert changed is not None
    assert "2억 원" in changed.facts["posting"]["summary"]
