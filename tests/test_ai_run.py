import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx

from crawler.ai_extraction import GMS_URL
from crawler.ai_run import run_ai_enrichment
from crawler.enrichment_store import ItemState, PageState
from crawler.sources.private_sites import BANKSALAD_TOPIC


def _fixtures(
    item_id: str,
    title: str,
    updated_at: str,
    body: str,
    responses: list[dict],
    *,
    include_listing: bool = True,
    extra_articles: dict[str, tuple[str, str]] | None = None,
):
    listing_payload = {
        "props": {
            "pageProps": {
                "dehydratedState": {
                    "queries": [
                        {
                            "queryKey": ["/articles", {"tagId": 63}],
                            "state": {
                                "data": {
                                    "data": (
                                        [
                                            {
                                                "id": int(item_id),
                                                "slug": f"fixture-{item_id}",
                                                "title": title,
                                                "updatedAt": updated_at,
                                            }
                                        ]
                                        if include_listing
                                        else []
                                    )
                                }
                            },
                        }
                    ]
                }
            }
        }
    }

    def make_article_html(article_id: str, article_title: str, article_body: str) -> str:
        article_payload = {
            "props": {
                "pageProps": {
                    "article": {
                        "id": int(article_id),
                        "title": article_title,
                        "mainContent": f"<p>{article_body}</p>",
                    }
                }
            }
        }
        return '<script id="__NEXT_DATA__">' + json.dumps(article_payload) + "</script>"

    article_html_by_id = {item_id: make_article_html(item_id, title, body)}
    for extra_id, (extra_title, extra_body) in (extra_articles or {}).items():
        article_html_by_id[extra_id] = make_article_html(extra_id, extra_title, extra_body)
    listing_html = '<script id="__NEXT_DATA__">' + json.dumps(listing_payload) + "</script>"
    calls: list[str] = []
    responses_to_send = list(responses)

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url) == BANKSALAD_TOPIC:
            return httpx.Response(200, text=listing_html, headers={"content-type": "text/html"})
        if str(request.url) == GMS_URL:
            if not responses_to_send:
                return httpx.Response(500, text="no fixture response")
            return httpx.Response(
                200,
                json={"output_text": json.dumps(responses_to_send.pop(0), ensure_ascii=False)},
            )
        if request.url.host == "www.banksalad.com":
            requested_id = request.url.path.rsplit("-", 1)[-1]
            article_html = article_html_by_id.get(requested_id)
            if article_html is not None:
                return httpx.Response(200, text=article_html, headers={"content-type": "text/html"})
        return httpx.Response(404, text="unexpected fixture URL")

    return httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=False), calls


def _relevant_response(rate: str = "연 2.2~3.3%") -> dict:
    return {
        "relevance": "relevant",
        "claims": [
            {
                "field": "eligibility",
                "value": "만 19~34세 무주택 청년 세대주",
                "evidence": "만 19~34세 무주택 청년 세대주를 위한 지원입니다.",
            },
            {
                "field": "benefits",
                "value": {"label": "금리", "value": rate},
                "evidence": f"기본금리는 {rate}입니다.",
            },
        ],
    }


def _listing_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class MemoryStore:
    def __init__(self) -> None:
        self.page = None
        self.items: dict[str, ItemState] = {}
        self.public: dict[str, dict] = {}
        self.revisions: list[dict] = []
        self.next_id = 1

    def page_state(self, source_code: str, page_url: str):
        assert source_code == "BANKSALAD"
        assert page_url == BANKSALAD_TOPIC
        return self.page

    def item_states(self, source_code: str, item_ids: list[str] | None = None):
        assert source_code == "BANKSALAD"
        if item_ids is None:
            return dict(self.items)
        return {item_id: self.items[item_id] for item_id in item_ids if item_id in self.items}

    def stage_candidates(self, items) -> None:
        for item in items:
            previous = self.items.get(item.item_id)
            source_updated_at = datetime.fromisoformat(item.updated_at)
            if previous is None:
                self.items[item.item_id] = ItemState(
                    source_code=item.source_code,
                    source_item_id=item.item_id,
                    source_title=item.title,
                    canonical_url=item.url,
                    content_id=None,
                    source_updated_at=source_updated_at,
                    normalized_content_hash=None,
                    evaluated_content_hash=None,
                    last_ai_status="PENDING_DETAIL",
                    retry_count=0,
                    last_checked_at=None,
                    content_snapshot={},
                )
            else:
                self.items[item.item_id] = replace(
                    previous,
                    source_title=item.title,
                    canonical_url=item.url,
                    source_updated_at=source_updated_at,
                    last_ai_status="PENDING_DETAIL",
                )

    def queue_candidates(self, source_code, page_url, page_hash, item_ids):
        pending = list(self.page.pending_item_ids) if self.page else []
        for item_id in item_ids:
            if item_id not in pending:
                pending.append(item_id)
        self.page = PageState(page_hash, tuple(pending))
        return pending

    def resolve_candidate(self, source_code, page_url, item_id):
        pending = [value for value in self.page.pending_item_ids if value != item_id]
        self.page = PageState(self.page.page_hash, tuple(pending))

    def mark_list_rejected(self, item, *, existing_content):
        state = self.items.get(item.item_id)
        if state is None:
            self.items[item.item_id] = ItemState(
                item.source_code,
                item.item_id,
                item.title,
                item.url,
                None,
                datetime.fromisoformat(item.updated_at),
                None,
                None,
                "LIST_REJECTED_EXISTING_REVIEW" if existing_content else "LIST_REJECTED",
                0,
                datetime.now(UTC),
                {},
            )

    def mark_unchanged(self, item):
        state = self.items[item.item_id]
        self.items[item.item_id] = replace(
            state,
            source_title=item.title,
            canonical_url=item.url,
            source_updated_at=(
                datetime.fromisoformat(item.updated_at)
                if item.updated_at
                else state.source_updated_at
            ),
            last_ai_status=(
                state.last_ai_status
                if state.last_ai_status
                in {
                    "IRRELEVANT_EXISTING_REVIEW",
                    "INSUFFICIENT_FACTS_EXISTING_REVIEW",
                    "LIST_REJECTED_EXISTING_REVIEW",
                }
                else "UNCHANGED"
            ),
            retry_count=0,
            last_checked_at=datetime.now(UTC),
        )

    def record_evaluation(self, item, content_hash, status):
        state = self.items.get(item.item_id)
        if state is None:
            state = ItemState(
                item.source_code,
                item.item_id,
                item.title,
                item.url,
                None,
                datetime.fromisoformat(item.updated_at),
                None,
                None,
                status,
                0,
                datetime.now(UTC),
                {},
            )
        self.items[item.item_id] = replace(
            state,
            source_title=item.title,
            canonical_url=item.url,
            source_updated_at=(
                datetime.fromisoformat(item.updated_at)
                if item.updated_at
                else state.source_updated_at
            ),
            normalized_content_hash=content_hash,
            evaluated_content_hash=content_hash,
            last_ai_status=status,
            retry_count=0,
            last_checked_at=datetime.now(UTC),
        )

    def mark_pending_publish(self, item, content_hash):
        state = self.items[item.item_id]
        self.items[item.item_id] = replace(
            state,
            normalized_content_hash=content_hash,
            last_ai_status="PENDING_PUBLISH",
            last_checked_at=datetime.now(UTC),
        )

    def record_failure(self, item, error_code):
        state = self.items.get(item.item_id)
        if state is not None:
            self.items[item.item_id] = replace(
                state,
                last_ai_status="RETRY",
                retry_count=state.retry_count + 1,
                last_checked_at=datetime.now(UTC),
            )

    def save_content(self, item, source_hash, title, category, summary, body, details):
        previous_state = self.items.get(item.item_id)
        source_updated_at = (
            datetime.fromisoformat(item.updated_at)
            if item.updated_at
            else previous_state.source_updated_at
            if previous_state is not None
            else None
        )
        snapshot = {
            "title": title,
            "category": category,
            "summary": summary,
            "body": body,
            "details": details.model_dump(mode="json", by_alias=True),
            "source_url": item.url,
        }
        existing = self.public.get(item.item_id)
        if existing is None:
            content_id = self.next_id
            self.next_id += 1
            self.public[item.item_id] = {
                "content_id": content_id,
                "source_code": item.source_code,
                "source_item_id": item.item_id,
                "is_published": True,
                "approved_at": True,
                **snapshot,
            }
            outcome = "PUBLISHED"
        else:
            content_id = existing["content_id"]
            if {key: existing[key] for key in snapshot} != snapshot:
                self.revisions.append(
                    {"before": {key: existing[key] for key in snapshot}, "after": snapshot}
                )
                self.public[item.item_id] = {
                    **existing,
                    **snapshot,
                }
                outcome = "UPDATED"
            else:
                outcome = "UNCHANGED"
        self.items[item.item_id] = ItemState(
            item.source_code,
            item.item_id,
            item.title,
            item.url,
            content_id,
            source_updated_at,
            source_hash,
            source_hash,
            outcome,
            0,
            datetime.now(UTC),
            snapshot,
        )
        return outcome


def test_new_item_is_published_once_then_unchanged_body_skips_ai() -> None:
    now = datetime.now(UTC)
    body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    client, calls = _fixtures(
        "991234567",
        "2026 청년 지원 혜택",
        _listing_time(now),
        body,
        [_relevant_response()],
    )
    store = MemoryStore()
    with client:
        first = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)
        second = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)

    assert first["published_count"] == 1
    assert first["failed_count"] == 0
    assert second["candidate_count"] == 1
    assert second["tracked_checked_count"] == 1
    assert second["estimated_update_detection_delay_hours"] == 12
    assert second["published_count"] == 0
    assert len(store.public) == 1
    assert store.public["991234567"]["is_published"] is True
    assert len([url for url in calls if url == GMS_URL]) == 1


def test_changed_body_updates_the_same_content_id_and_records_revision() -> None:
    now = datetime.now(UTC)
    first_body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    updated_body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.0~3.1%입니다."
    first_client, _ = _fixtures(
        "991234568", "2026 청년 지원 혜택", _listing_time(now), first_body, [_relevant_response()]
    )
    changed_client, _ = _fixtures(
        "991234568",
        "2026 청년 지원 혜택",
        _listing_time(now + timedelta(hours=12)),
        updated_body,
        [_relevant_response("연 2.0~3.1%")],
    )
    store = MemoryStore()
    with first_client:
        first = run_ai_enrichment(store, first_client, "fixture-key", publish_enabled=True, now=now)
    original_id = store.public["991234568"]["content_id"]
    with changed_client:
        updated = run_ai_enrichment(
            store,
            changed_client,
            "fixture-key",
            publish_enabled=True,
            now=now + timedelta(hours=12),
        )

    assert first["published_count"] == 1
    assert updated["updated_count"] == 1
    assert store.public["991234568"]["content_id"] == original_id
    assert store.public["991234568"]["is_published"] is True
    assert store.public["991234568"]["approved_at"] is True
    assert len(store.revisions) == 1
    assert "연 2.0~3.1%" in store.public["991234568"]["body"]


def test_tracked_item_is_checked_after_leaving_the_listing_page() -> None:
    now = datetime.now(UTC)
    item_id = "991234573"
    title = "2026 청년 지원 혜택"
    first_body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    changed_body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.0~3.1%입니다."
    first_client, _ = _fixtures(
        item_id, title, _listing_time(now), first_body, [_relevant_response()]
    )
    updated_client, _ = _fixtures(
        item_id,
        title,
        _listing_time(now + timedelta(hours=12)),
        changed_body,
        [_relevant_response("연 2.0~3.1%")],
        include_listing=False,
        extra_articles={item_id: ("2026 청년 주거 지원 혜택", changed_body)},
    )
    store = MemoryStore()
    with first_client:
        run_ai_enrichment(store, first_client, "fixture-key", publish_enabled=True, now=now)
    original_id = store.public[item_id]["content_id"]
    with updated_client:
        result = run_ai_enrichment(
            store,
            updated_client,
            "fixture-key",
            publish_enabled=True,
            now=now + timedelta(hours=12),
        )

    assert result["listing_count"] == 0
    assert result["tracked_checked_count"] == 1
    assert result["updated_count"] == 1
    assert store.public[item_id]["content_id"] == original_id
    assert "연 2.0~3.1%" in store.public[item_id]["body"]


def test_title_only_change_reuses_verified_details_without_an_ai_call() -> None:
    now = datetime.now(UTC)
    body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    first_client, _ = _fixtures(
        "991234571", "2026 청년 지원 혜택", _listing_time(now), body, [_relevant_response()]
    )
    changed_client, calls = _fixtures(
        "991234571",
        "2026 청년 주거 지원 혜택",
        _listing_time(now + timedelta(hours=12)),
        body,
        [],
    )
    store = MemoryStore()
    with first_client:
        first = run_ai_enrichment(store, first_client, "fixture-key", publish_enabled=True, now=now)
    original_id = store.public["991234571"]["content_id"]
    with changed_client:
        changed = run_ai_enrichment(
            store,
            changed_client,
            "fixture-key",
            publish_enabled=True,
            now=now + timedelta(hours=12),
        )

    assert first["published_count"] == 1
    assert changed["updated_count"] == 1
    assert store.public["991234571"]["content_id"] == original_id
    assert store.public["991234571"]["title"] == "2026 청년 주거 지원 혜택"
    assert len([url for url in calls if url == GMS_URL]) == 0


def test_irrelevant_item_is_evaluated_without_public_insert_or_repeat_call() -> None:
    now = datetime.now(UTC)
    body = "일반 사용 후기입니다."
    client, calls = _fixtures(
        "991234569",
        "2026 청년 지원 혜택",
        _listing_time(now),
        body,
        [{"relevance": "irrelevant", "claims": []}],
    )
    store = MemoryStore()
    with client:
        first = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)
        second = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)

    assert first["irrelevant_count"] == 1
    assert second["candidate_count"] == 0
    assert store.public == {}
    assert store.items["991234569"].last_ai_status == "IRRELEVANT"
    assert len([url for url in calls if url == GMS_URL]) == 1


def test_irrelevant_update_preserves_an_existing_public_row_and_review_status() -> None:
    now = datetime.now(UTC)
    item_id = "991234574"
    title = "2026 청년 지원 혜택"
    original_body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    irrelevant_body = "이 글은 일반 사용 후기입니다."
    first_client, _ = _fixtures(
        item_id, title, _listing_time(now), original_body, [_relevant_response()]
    )
    irrelevant_client, _ = _fixtures(
        item_id,
        title,
        _listing_time(now + timedelta(hours=12)),
        irrelevant_body,
        [{"relevance": "irrelevant", "claims": []}],
    )
    repeat_client, _ = _fixtures(
        item_id,
        title,
        _listing_time(now + timedelta(hours=24)),
        irrelevant_body,
        [],
    )
    store = MemoryStore()
    with first_client:
        run_ai_enrichment(store, first_client, "fixture-key", publish_enabled=True, now=now)
    original_public = dict(store.public[item_id])
    with irrelevant_client:
        result = run_ai_enrichment(
            store,
            irrelevant_client,
            "fixture-key",
            publish_enabled=True,
            now=now + timedelta(hours=12),
        )
    with repeat_client:
        repeated = run_ai_enrichment(
            store,
            repeat_client,
            "fixture-key",
            publish_enabled=True,
            now=now + timedelta(hours=24),
        )

    assert result["irrelevant_count"] == 1
    assert repeated["processed_count"] == 0
    assert store.public[item_id] == original_public
    assert store.items[item_id].last_ai_status == "IRRELEVANT_EXISTING_REVIEW"


def test_insufficient_verified_facts_are_evaluated_without_repeating_ai() -> None:
    now = datetime.now(UTC)
    body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다."
    response = {
        "relevance": "relevant",
        "claims": [
            {
                "field": "eligibility",
                "value": "만 19~34세 무주택 청년 세대주",
                "evidence": body,
            }
        ],
    }
    client, calls = _fixtures(
        "991234572", "2026 청년 지원 혜택", _listing_time(now), body, [response]
    )
    store = MemoryStore()
    with client:
        first = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)
        second = run_ai_enrichment(store, client, "fixture-key", publish_enabled=True, now=now)

    assert first["irrelevant_count"] == 1
    assert second["candidate_count"] == 0
    assert store.public == {}
    assert store.items["991234572"].last_ai_status == "INSUFFICIENT_FACTS"
    assert len([url for url in calls if url == GMS_URL]) == 1


def test_disabled_publication_does_not_write_content() -> None:
    now = datetime.now(UTC)
    body = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."
    client, _ = _fixtures(
        "991234570", "2026 청년 지원 혜택", _listing_time(now), body, [_relevant_response()]
    )
    store = MemoryStore()
    with client:
        result = run_ai_enrichment(store, client, "fixture-key", publish_enabled=False, now=now)

    assert result["pending_publish_count"] == 1
    assert store.public == {}
    assert store.items["991234570"].last_ai_status == "PENDING_PUBLISH"
