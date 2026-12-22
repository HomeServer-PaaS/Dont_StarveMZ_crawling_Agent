from datetime import UTC, datetime

import httpx

from crawler.private_run import collect
from crawler.sources.private_sites import Listing


class Sink:
    def __init__(self) -> None:
        self.saved = []

    def existing_keys(self, codes):
        assert codes == ["BANKSALAD"] * 5
        return {("BANKSALAD", "0")}

    def submit(self, run_id, candidates):
        self.saved.extend(candidates)
        return len(candidates)


def test_collect_skips_existing_ids_and_stale_items_and_caps_details(monkeypatch) -> None:
    now = datetime.now(UTC).isoformat()
    items = [
        Listing(
            "BANKSALAD",
            str(i),
            "2026 청년 전세자금 지원 조건",
            f"https://www.banksalad.com/articles/{i}",
            updated_at=now,
        )
        for i in range(4)
    ]
    items.append(
        Listing(
            "BANKSALAD",
            "stale",
            "2024 청년버팀목전세대출 조건",
            "https://www.banksalad.com/articles/stale",
            updated_at=now,
        )
    )
    monkeypatch.setattr("crawler.private_run.discover", lambda client: items)
    calls = []

    def fake_detail(client, item):
        calls.append(item.item_id)
        return (
            "만 19~34세 무주택 청년 세대주가 신청할 수 있어요. "
            "기본금리는 연 2.2~3.3%입니다. "
            "대출한도는 보증금의 80%와 1.5억원 중 적은 금액이에요."
        )

    monkeypatch.setattr("crawler.private_run.detail", fake_detail)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    sink = Sink()
    with httpx.Client() as client:
        count, submitted = collect(sink, client=client)
    assert count == 3
    assert submitted == 3
    assert calls == ["1", "2", "3"]
    assert len(sink.saved) == 3
