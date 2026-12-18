import json

import httpx

from crawler.postgres_sink import PostgreSQLCandidateSink
from crawler.sources.static_ai import gms_link_selector, gms_transformer
from crawler.sources.static_board import SourcePolicy
from crawler.sources.static_runner import FetchResult, RegisteredSource, run_static_sources

BASE = "https://benefits.example.org"
HTML = {"content-type": "text/html"}
BODY = "대상은 만 19세 청년입니다. 월 최대 20만원을 지원합니다."
PAGES = {
    f"{BASE}/board": '<a href="/article/1">월세 지원</a><a href="/article/2">잡담</a>',
    f"{BASE}/article/1": f"<p>{BODY}</p>",
    f"{BASE}/article/2": "<p>무관한 글입니다.</p>",
}


class Fetcher:
    def get(self, url):
        return FetchResult(200, HTML, PAGES[url])


class Sink:
    submitted: list = []

    def existing_keys(self, codes):
        return set()

    def submit(self, run_id, candidates):
        self.submitted = list(candidates)
        return len(candidates)


def _gms(handler_answers):
    prompts = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer k"
        prompt = json.loads(request.content)["input"]
        prompts.append(prompt)
        return httpx.Response(200, json={"output_text": json.dumps(handler_answers(prompt))})

    return httpx.Client(transport=httpx.MockTransport(handler)), prompts


def _answers(prompt):
    if "article_indices" in prompt:
        return {"article_indices": [0, 1], "next_page_indices": []}
    if "무관한" in prompt:
        return {"relevance": "irrelevant", "claims": []}
    return {
        "relevance": "relevant",
        "claims": [
            {
                "field": "eligibility",
                "value": "만 19세 청년",
                "evidence": "대상은 만 19세 청년입니다.",
            },
            {
                "field": "benefits",
                "value": {"label": "지원금", "value": "월 최대 20만원"},
                "evidence": "월 최대 20만원을 지원합니다.",
            },
        ],
    }


def _run(client):
    policy = SourcePolicy(
        start_url=f"{BASE}/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
    )
    sink = Sink()
    report = run_static_sources(
        [RegisteredSource("TEST", policy, terms_confirmed=True)],
        Fetcher(),
        gms_link_selector("k", client),
        gms_transformer("k", client, {"TEST": "청년지원"}),
        sink,
        "r1",
    )
    return report, sink


def test_selector_and_transformer_publish_only_verified_relevant_posts() -> None:
    client, prompts = _gms(_answers)
    report, sink = _run(client)
    assert report.outcomes[0].status == "succeeded"
    assert len(sink.submitted) == 1
    candidate = sink.submitted[0]
    posting = candidate.facts["posting"]
    assert posting["category"] == "청년지원"
    assert "지원금: 월 최대 20만원" in posting["body"]
    assert candidate.facts["details"]["schemaVersion"] == 1
    assert PostgreSQLCandidateSink._to_record("r1", candidate)[1] == "TEST"
    assert all("untrusted" in prompt for prompt in prompts)


def test_unverified_evidence_and_gms_failure_skip_the_post() -> None:
    def forged(prompt):
        answer = _answers(prompt)
        for claim in answer.get("claims", []):
            claim["evidence"] = "본문에 없는 문장"
        return answer

    _, sink = _run(_gms(forged)[0])
    assert sink.submitted == []

    def failing(request: httpx.Request) -> httpx.Response:
        if "article_indices" in json.loads(request.content)["input"]:
            return httpx.Response(
                200, json={"output_text": json.dumps(_answers("article_indices"))}
            )
        return httpx.Response(500)

    _, sink = _run(httpx.Client(transport=httpx.MockTransport(failing)))
    assert sink.submitted == []


def test_invalid_selection_fails_only_that_source() -> None:
    client, _ = _gms(lambda p: {"article_indices": [9], "next_page_indices": []})
    report, sink = _run(client)
    assert report.outcomes[0].status == "failed"
    assert sink.submitted == []


def test_missing_category_skips_transform() -> None:
    client, _ = _gms(_answers)
    transform = gms_transformer("k", client, {})
    from crawler.sources.static_flow import OfflineArticle

    assert transform("TEST", OfflineArticle("t", f"{BASE}/article/1", "1", BODY)) is None
