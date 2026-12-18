from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from pydantic import ValidationError

from crawler.ai_extraction import (
    AIResponseError,
    build_details,
    extract_article_claims,
    listing_hash,
    normalize_text,
    select_listing_ids,
    sha256_text,
)
from crawler.enrichment_models import ContentDetails
from crawler.enrichment_store import ItemState, PostgreSQLEnrichmentStore
from crawler.private_run import category_of
from crawler.sources.private_sites import (
    BANKSALAD_TOPIC,
    Listing,
    SourceAccessError,
    detail,
    discover,
)

MAX_ITEMS_PER_RUN = 3
MAX_TRACKED_CHECKS_WITH_NEW_BACKLOG = 2
_RECENCY_DAYS = 180
_RUN_INTERVAL_HOURS = 12
_TRACKED_RETRY_STATUSES = {
    "NEEDS_ENRICHMENT",
    "PENDING_DETAIL",
    "PENDING_PUBLISH",
    "RETRY",
}
_TERMINAL_REVIEW_STATUSES = ("IRRELEVANT", "INSUFFICIENT_FACTS")


def _source_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _is_recent_new_item(item: Listing, now: datetime) -> bool:
    updated_at = _source_time(item.updated_at)
    return updated_at is not None and updated_at >= now - timedelta(days=_RECENCY_DAYS)


def _eligible_new_item(item: Listing, now: datetime) -> bool:
    return (
        item.source_code == "BANKSALAD"
        and category_of(item.title) is not None
        and _is_recent_new_item(item, now)
    )


def _needs_body_check(item: Listing, state: ItemState) -> bool:
    source_time = _source_time(item.updated_at)
    if state.last_ai_status in _TRACKED_RETRY_STATUSES:
        return True
    if item.title != state.source_title or item.url != state.canonical_url:
        return True
    if source_time is None or state.source_updated_at is None:
        return True
    if source_time != state.source_updated_at:
        return True
    return (
        state.evaluated_content_hash is None
        or state.normalized_content_hash != state.evaluated_content_hash
    )


def _public_metadata_changed(item: Listing, state: ItemState) -> bool:
    return item.title != state.content_snapshot.get(
        "title"
    ) or item.url != state.content_snapshot.get("source_url")


def _details_from_snapshot(state: ItemState) -> ContentDetails | None:
    details = state.content_snapshot.get("details")
    if not isinstance(details, dict) or details.get("schemaVersion") != 1:
        return None
    try:
        return ContentDetails.model_validate(details)
    except ValidationError:
        return None


def _render_posting(
    item: Listing, details: ContentDetails, state: ItemState | None
) -> tuple[str, str, str, str]:
    category = category_of(item.title)
    if category is None and state is not None:
        category = state.content_snapshot.get("category")
    if not isinstance(category, str) or not category.strip():
        raise ValueError("Verified posting category is missing")

    summary_parts = []
    if details.eligibility:
        summary_parts.append(details.eligibility[0])
    if details.benefits:
        summary_parts.append(f"{details.benefits[0].label}: {details.benefits[0].value}")
    if details.period.display_text:
        summary_parts.append(details.period.display_text)
    if not summary_parts:
        raise ValueError("No verified facts are available for a summary")
    summary = " · ".join(summary_parts)[:500]

    period_values = []
    if details.period.display_text:
        period_values.append(details.period.display_text)
    else:
        period_values.extend(
            value
            for value in (details.period.start_date, details.period.end_date)
            if value is not None
        )

    sections: list[tuple[str, list[str]]] = [
        ("대상", details.eligibility),
        (
            "혜택",
            [f"{benefit.label}: {benefit.value}" for benefit in details.benefits],
        ),
        ("기간", period_values),
        ("조건", details.conditions),
        (
            "신청 방법",
            ([details.application.method] if details.application.method else [])
            + details.application.steps,
        ),
        ("준비 서류", details.documents),
        ("유의사항", details.cautions),
    ]
    body_parts = [
        f"{heading}\n" + "\n".join(f"- {value}" for value in values)
        for heading, values in sections
        if values
    ]
    body = "\n\n".join(body_parts)
    if not body:
        raise ValueError("No verified facts are available for a body")
    return item.title.strip()[:200], category[:50], summary, body


def _item_from_state(state: ItemState) -> Listing | None:
    source_title = state.source_title or state.content_snapshot.get("title")
    if not isinstance(source_title, str) or not source_title.strip() or not state.canonical_url:
        return None
    return Listing(
        state.source_code,
        state.source_item_id,
        source_title,
        state.canonical_url,
        updated_at=None,
    )


def _write_existing_metadata(
    store: PostgreSQLEnrichmentStore,
    item: Listing,
    state: ItemState,
    details: ContentDetails,
    content_hash: str,
    publish_enabled: bool,
) -> str:
    title, category, summary, body = _render_posting(item, details, state)
    if not publish_enabled:
        store.mark_pending_publish(item, content_hash)
        return "PENDING_PUBLISH"
    return store.save_content(item, content_hash, title, category, summary, body, details)


def _result() -> dict[str, int]:
    return {
        "listing_count": 0,
        "tracked_count": 0,
        "tracked_checked_count": 0,
        "estimated_update_detection_delay_hours": 0,
        "candidate_count": 0,
        "processed_count": 0,
        "published_count": 0,
        "updated_count": 0,
        "unchanged_count": 0,
        "irrelevant_count": 0,
        "pending_publish_count": 0,
        "failed_count": 0,
        "pending_count": 0,
    }


def _tracked_priority(item: Listing, state: ItemState) -> tuple[int, datetime, str]:
    changed_marker = (
        (source_time := _source_time(item.updated_at)) is not None
        and state.source_updated_at is not None
        and source_time != state.source_updated_at
    )
    needs_retry = state.last_ai_status in _TRACKED_RETRY_STATUSES
    priority = 0 if changed_marker or needs_retry else 1
    last_checked = state.last_checked_at or datetime.min.replace(tzinfo=UTC)
    return priority, last_checked, item.item_id


def run_ai_enrichment(
    store: PostgreSQLEnrichmentStore,
    client: httpx.Client,
    api_key: str,
    *,
    publish_enabled: bool,
    now: datetime | None = None,
) -> dict[str, int]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    results = _result()
    items = discover(client, codes=("BANKSALAD",))
    results["listing_count"] = len(items)

    page_hash = listing_hash(items)
    page_state = store.page_state("BANKSALAD", BANKSALAD_TOPIC)
    page_changed = page_state is None or page_state.page_hash != page_hash
    by_id = {item.item_id: item for item in items}
    current_listing_ids = set(by_id)
    states = store.item_states("BANKSALAD")

    pending_ids = list(page_state.pending_item_ids) if page_state is not None else []
    if page_changed:
        candidates = []
        for item in items:
            state = states.get(item.item_id)
            if state is None:
                if _eligible_new_item(item, now):
                    candidates.append(item)
            elif state.content_id is None and _needs_body_check(item, state):
                candidates.append(item)

        if len(candidates) > MAX_ITEMS_PER_RUN:
            selected_ids = select_listing_ids(candidates, api_key, client)
            selected = {key.split(":", 1)[1] for key in selected_ids}
        else:
            selected = {item.item_id for item in candidates}

        selected_items = [item for item in candidates if item.item_id in selected]
        for item in candidates:
            if item.item_id not in selected:
                state = states.get(item.item_id)
                store.mark_list_rejected(
                    item, existing_content=state is not None and state.content_id is not None
                )
        store.stage_candidates(selected_items)
        pending_ids = store.queue_candidates(
            "BANKSALAD", BANKSALAD_TOPIC, page_hash, [item.item_id for item in selected_items]
        )
        states = store.item_states("BANKSALAD")

    for item_id in pending_ids:
        if item_id not in by_id:
            state = states.get(item_id)
            reconstructed = _item_from_state(state) if state is not None else None
            if reconstructed is not None:
                by_id[item_id] = reconstructed

    tracked_items: list[tuple[int, datetime, str, Listing, ItemState, bool]] = []
    for item_id, state in states.items():
        if state.content_id is None:
            continue
        item = by_id.get(item_id)
        off_page = item_id not in current_listing_ids
        if item is None:
            item = _item_from_state(state)
        if item is None:
            continue
        tracked_items.append((*_tracked_priority(item, state), item, state, off_page))
    tracked_items.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

    pending_new_ids = []
    for item_id in pending_ids:
        state = states.get(item_id)
        if state is None or state.content_id is None:
            pending_new_ids.append(item_id)
    for item_id, state in states.items():
        if (
            state.content_id is None
            and state.last_ai_status in _TRACKED_RETRY_STATUSES
            and item_id not in pending_new_ids
        ):
            pending_new_ids.append(item_id)

    for item_id in pending_new_ids:
        if item_id not in by_id:
            state = states.get(item_id)
            reconstructed = _item_from_state(state) if state is not None else None
            if reconstructed is not None:
                by_id[item_id] = reconstructed

    tracked_budget = min(
        len(tracked_items),
        MAX_TRACKED_CHECKS_WITH_NEW_BACKLOG if pending_new_ids else MAX_ITEMS_PER_RUN,
    )
    selected_tracked = tracked_items[:tracked_budget]
    new_budget = max(0, MAX_ITEMS_PER_RUN - len(selected_tracked))
    selected_new_ids = pending_new_ids[:new_budget]
    work_items = [
        (item_id, item, state, off_page)
        for _priority, _checked, item_id, item, state, off_page in selected_tracked
    ]
    for item_id in selected_new_ids:
        item = by_id.get(item_id)
        if item is None:
            continue
        work_items.append((item_id, item, states.get(item_id), item_id not in current_listing_ids))

    results["tracked_count"] = len(tracked_items)
    results["tracked_checked_count"] = len(selected_tracked)
    tracked_slots = MAX_TRACKED_CHECKS_WITH_NEW_BACKLOG if pending_new_ids else MAX_ITEMS_PER_RUN
    if tracked_items:
        results["estimated_update_detection_delay_hours"] = (
            (len(tracked_items) + tracked_slots - 1) // tracked_slots
        ) * _RUN_INTERVAL_HOURS
    results["candidate_count"] = len(work_items)

    for item_id, item, state, off_page in work_items:
        try:
            source_body = detail(client, item, allow_title_change=off_page)
            normalized_body = normalize_text(source_body)
            source_hash = sha256_text(normalized_body)

            if state is not None and state.evaluated_content_hash == source_hash:
                if (
                    state.content_id is not None
                    and _public_metadata_changed(item, state)
                    and not state.last_ai_status.startswith(_TERMINAL_REVIEW_STATUSES)
                ):
                    details = _details_from_snapshot(state)
                    if details is not None:
                        outcome = _write_existing_metadata(
                            store, item, state, details, source_hash, publish_enabled
                        )
                        if outcome == "PENDING_PUBLISH":
                            results["pending_publish_count"] += 1
                            continue
                        store.resolve_candidate("BANKSALAD", BANKSALAD_TOPIC, item_id)
                        if outcome == "UPDATED":
                            results["updated_count"] += 1
                        else:
                            results["unchanged_count"] += 1
                        continue
                store.mark_unchanged(item)
                store.resolve_candidate("BANKSALAD", BANKSALAD_TOPIC, item_id)
                results["unchanged_count"] += 1
                continue

            extraction = extract_article_claims(item.title, normalized_body, api_key, client)
            status, details = build_details(extraction, normalized_body)
        except SourceAccessError as exc:
            if exc.status in {403, 429}:
                raise
            store.record_failure(item, f"SOURCE_HTTP_{exc.status}")
            results["failed_count"] += 1
            continue
        except (AIResponseError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
            store.record_failure(item, type(exc).__name__)
            results["failed_count"] += 1
            continue
        except Exception as exc:
            store.record_failure(item, type(exc).__name__)
            results["failed_count"] += 1
            continue

        results["processed_count"] += 1
        if status in {"IRRELEVANT", "INSUFFICIENT_FACTS"}:
            if state is not None and state.content_id is not None:
                status = f"{status}_EXISTING_REVIEW"
            store.record_evaluation(item, source_hash, status)
            store.resolve_candidate("BANKSALAD", BANKSALAD_TOPIC, item_id)
            results["irrelevant_count"] += 1
            continue

        if details is None:
            store.record_failure(item, "MISSING_DETAILS")
            results["failed_count"] += 1
            continue

        title, category, summary, body = _render_posting(item, details, state)
        if not publish_enabled:
            store.mark_pending_publish(item, source_hash)
            results["pending_publish_count"] += 1
            continue

        try:
            outcome = store.save_content(
                item,
                source_hash,
                title,
                category,
                summary,
                body,
                details,
            )
        except Exception as exc:
            store.record_failure(item, type(exc).__name__)
            results["failed_count"] += 1
            continue
        store.resolve_candidate("BANKSALAD", BANKSALAD_TOPIC, item_id)
        if outcome == "PUBLISHED":
            results["published_count"] += 1
        elif outcome == "UPDATED":
            results["updated_count"] += 1
        else:
            results["unchanged_count"] += 1

    final_page_state = store.page_state("BANKSALAD", BANKSALAD_TOPIC)
    results["pending_count"] = len(final_page_state.pending_item_ids) if final_page_state else 0
    return results
