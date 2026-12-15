from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta

import httpx

from crawler.models import Candidate
from crawler.sources.private_sites import Listing, detail, discover

GMS_URL = "https://gms.ssafy.io/gmsapi/api.openai.com/v1/responses"
_CATEGORIES = (
    ("월정액 결제", ("구독", "OTT", "넷플릭스", "쿠팡", "배달", "월정액")),
    ("통신", ("통신", "요금제", "휴대폰", "알뜰폰", "인터넷 요금")),
    ("카드", ("카드", "체크카드")),
    ("청년지원", ("청년", "대학생", "취업지원", "주거지원", "월세지원")),
    ("금융", ("적금", "대출", "이자", "예금", "금융")),
)
_EXCLUDE = ("질문", "후기", "[종료]", "마감", "핫딜", "특가", "쿠폰", "최저가")
_AMOUNT = re.compile(r"(?<!\d)(?:\d{1,3}(?:,\d{3})*|\d+)\s*(?:만\s*원|억\s*원|천\s*원|원|%)(?!\d)")


def category_of(title: str) -> str | None:
    text = title.casefold()
    if any(word.casefold() in text for word in _EXCLUDE):
        return None
    years = [int(year) for year in re.findall(r"(?<!\d)20\d{2}(?!\d)", title)]
    if years and max(years) < datetime.now(UTC).year:
        return None
    for category, words in _CATEGORIES:
        if any(word.casefold() in text for word in words):
            return category
    return None


def _fallback(items: list[Listing]) -> list[Listing]:
    return sorted(
        items,
        key=lambda item: (
            item.published_at is None,
            item.published_at or "",
            item.source_code,
            item.item_id,
        ),
    )[:3]


def _gms_select(items: list[Listing], api_key: str, client: httpx.Client) -> list[Listing]:
    by_id = {f"{item.source_code}:{item.item_id}": item for item in items}
    metadata = [
        {
            "id": key,
            "source": item.source_code,
            "title": item.title,
            "publishedAt": item.published_at,
        }
        for key, item in by_id.items()
    ]
    response = client.post(
        GMS_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "gpt-6-luna",
            "input": (
                "Pick at most three relevant savings-benefit items. Return only a JSON object "
                "with selected_ids (array of IDs) and reasons (object keyed by ID). "
                "Do not add facts not present in the metadata: "
                + json.dumps(metadata, ensure_ascii=False)
            ),
        },
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()
    text = data.get("output_text")
    if not isinstance(text, str):
        text = "".join(
            part.get("text", "")
            for output in data.get("output", [])
            for part in output.get("content", [])
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    result = json.loads(text)
    ids = result["selected_ids"]
    reasons = result["reasons"]
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 3
        or any(not isinstance(item, str) or item not in by_id for item in ids)
        or len(set(ids)) != len(ids)
        or not isinstance(reasons, dict)
        or any(not isinstance(reasons.get(item), str) for item in ids)
    ):
        raise ValueError("GMS returned invalid candidate IDs or reasons")
    return [by_id[item] for item in ids]


def select(items: list[Listing], client: httpx.Client) -> list[Listing]:
    if len(items) <= 3:
        return items
    key = os.environ.get("LLM_API_KEY", "").strip()
    if key:
        try:
            return _gms_select(items, key, client)
        except ValueError, KeyError, TypeError, httpx.HTTPError:
            pass
    return _fallback(items)


def prepare(item: Listing, body: str) -> Candidate | None:
    category = category_of(item.title)
    if category is None or len(body) < 60:
        return None
    amounts = list(dict.fromkeys(_AMOUNT.findall(body)))[:3]
    if not amounts:
        return None
    name = re.split(r"[:：|!]| 조건| 신청| 총정리| 후기| 혜택", item.title, maxsplit=1)[0]
    name = name.strip(" -·").removesuffix("에 대해")
    if not name or len(name) > 140:
        return None
    title = f"{name} 혜택 안내"
    figures = ", ".join(amounts)
    summary = (
        f"{title} 관련 원문에서 금액·비율 {figures}을 확인했습니다. 적용 조건은 원문을 확인하세요."
    )
    posting = (
        f"{title}\n\n원문에서 확인된 금액·비율: {figures}\n"
        "대상, 기간, 신청 조건과 현재 진행 여부는 원문에서 확인하세요.\n"
        f"출처: {item.url}"
    )
    return Candidate.model_validate(
        {
            "sourceCode": item.source_code,
            "sourceItemId": item.item_id,
            "sourceUrl": item.url,
            "collectedAt": datetime.now(UTC).isoformat(),
            "facts": {
                "detectedAmounts": amounts,
                "posting": {
                    "title": title,
                    "category": category,
                    "summary": summary[:500],
                    "body": posting,
                },
            },
        }
    )


def collect(
    sink, *, timeout_seconds: float = 10, client: httpx.Client | None = None
) -> tuple[int, int]:
    def execute(http: httpx.Client) -> tuple[int, int]:
        all_items = discover(http)
        if not all_items:
            return 0, 0
        keys = sink.existing_keys([item.source_code for item in all_items])
        seen: set[tuple[str, str]] = set()
        items = []
        for item in all_items:
            if item.source_code == "BANKSALAD":
                try:
                    updated = datetime.fromisoformat(item.updated_at or "")
                except ValueError:
                    continue
                if updated.tzinfo is None or updated < datetime.now(UTC) - timedelta(days=180):
                    continue
            key = (item.source_code, item.item_id)
            if key not in keys and key not in seen and category_of(item.title):
                items.append(item)
                seen.add(key)
        chosen = select(items, http)
        candidates = []
        for item in chosen:
            try:
                candidate = prepare(item, detail(http, item))
            except ValueError, KeyError, TypeError, httpx.HTTPError:
                continue
            if candidate is not None:
                candidates.append(candidate)
        if candidates:
            sink.submit("private-sources", candidates)
        return len(items), len(candidates)

    if client is not None:
        return execute(client)
    with httpx.Client(
        timeout=timeout_seconds,
        follow_redirects=False,
        headers={"User-Agent": "DontStarveMZ-Crawling-Agent/0.1", "Accept": "text/html"},
    ) as http:
        return execute(http)
