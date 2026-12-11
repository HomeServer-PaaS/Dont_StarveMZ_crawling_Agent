# 굶지마 MZ 절약 정보 크롤링 Agent

공식 출처의 절약 정보를 검증된 공통 후보 형식으로 바꾸어 Web Backend에 전달하는 결정적 배치 프로그램입니다.

## 현재 구현 범위

- Python 3.14 프로젝트 설정과 잠금 파일을 사용합니다.
- 공통 후보 모델은 출처 ID, 원문 URL, 시간대 포함 수집 시각, JSON-safe facts의 구조를 검사합니다.
  모델 검증만으로 facts의 사실 여부를 확인하지는 않습니다.
- 출처 어댑터별 오류를 분리하고 실행별 결과를 JSON 한 줄로 출력합니다.
- `--dry-run --fixture`는 합성 후보를 검증하고 DB·Backend에 쓰지 않습니다.
- `--save-fixture --fixture`는 합성 게시물 fixture를 로컬 PostgreSQL 시험 테이블에 저장합니다.
- `--save-local --source korea-policy-news`는 대한민국 정책브리핑 기사 한 건을 로컬 PostgreSQL에 저장합니다.
- Backend HTTP 전송 경계는 테스트용 모의 응답으로 검증합니다.
- `korea-policy-news`는 기사 텍스트만 읽고 출처와 공공누리 제1유형 표시를 후보에 남깁니다.
  이미지·동영상·첨부 파일은 수집하지 않습니다.
- 이 MVP는 2027년 정책 계획을 소개하는 기사 한 건만 다룹니다.
  현재 신청 가능한 개별 사업 안내가 아닙니다.
- 온통청년·정부24·부산청년플랫폼 크롤러와 Kubernetes CronJob은 아직 연결하지 않았습니다.
  각 사이트의 자동 수집·복제·재사용 허가가 확인되기 전에는 추가하지 않습니다.
- 기본 실행은 기사 한 페이지만 요청하고 API 호출·페이지 이동·자동 재시도를 하지 않습니다.
  `--every-six-hours`를 명시하면 Agent 프로세스가 실행을 마친 뒤 6시간마다 같은 페이지를 다시 읽습니다.

Backend의 후보 수집 API도 아직 구현되지 않았습니다.

## 개발 환경

Python 3.14와 `uv`를 설치한 뒤 저장소 루트에서 실행합니다.

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## 로컬 dry-run

저장소의 합성 fixture로 후보 모델과 실행 흐름을 확인할 수 있습니다.

```bash
uv run python -m crawler --dry-run --fixture tests/fixtures/dry-run-candidates.json
```

Fixture 실행은 `DRY_RUN_FIXTURE` 출처 코드만 허용합니다.

`--dry-run`은 fixture를 검증하고 집계만 출력하며 DB에 쓰지 않습니다.

`--fixture`는 `--dry-run` 또는 `--save-fixture`와 함께 명시해야 합니다.

실행 로그에는 실행 ID, 출처 코드, 건수, 상태, 오류 종류만 기록합니다.

Fixture 경로 없이 실행하면 활성화된 출처가 없다는 이유로 종료 코드 `2`를 반환합니다.

## 로컬 PostgreSQL fixture 저장

`--save-fixture`는 별도의 합성 게시물 fixture를 `crawler_posting_record`에 저장합니다.

실제 출처를 호출하거나 Backend에 전송하지 않습니다.

fixture의 `facts.posting`에는 `title`, `category`, `summary`, `body`가 필요합니다.

같은 `(source_code, source_item_id)`를 다시 저장하면 해당 행을 갱신하고 `review_status`는 유지합니다.

원천 게시·수정 시각은 시간대가 포함된 값만 저장합니다.
시간대가 없는 값은 임의 변환하지 않고 저장 전에 실패하며, 값 자체가 없으면 `NULL`로 둡니다.

접속 URL은 환경 변수 `POSTGRES_DATABASE_URL`로 전달합니다.

저장 모드는 loopback IP 주소만 허용하고 hostname·URI host override·다중 host는 거부합니다.

```bash
export POSTGRES_DATABASE_URL='postgresql://portal_app:<password>@<loopback-ip>:<port>/<database>'
uv run python -m crawler --save-fixture --fixture tests/fixtures/postgres-postings.json
```

값은 예시입니다.

실제 DB URL에는 로컬 앱 계정의 비밀번호를 사용하고 저장소·로그에 넣지 않습니다.

`CRAWLER_TEST_DATABASE_URL`을 지정하면 PostgreSQL 통합 테스트가 실제 DB에 두 개의 synthetic fixture 행을 upsert합니다.

이 테스트는 변수를 지정하지 않으면 건너뜁니다.

```bash
CRAWLER_TEST_DATABASE_URL="$POSTGRES_DATABASE_URL" uv run pytest tests/test_postgres_sink.py
```

## 단일 대한민국 정책브리핑 페이지 MVP

`korea-policy-news`는 대한민국 정책브리핑 기사 `newsId=148970791` 한 페이지의 텍스트만 읽습니다.

`source_item_id`에는 URL의 `newsId`를 사용하므로 다시 저장하면 같은 레코드를 upsert합니다.

이 페이지는 텍스트에 공공누리 제1유형(출처표시)이 표시되어 있습니다.
후보에는 출처와 이용조건을 기록하고, 이미지·동영상·첨부 파일은 가져오지 않습니다.

기사는 2027년 정책 계획을 소개하므로, 현재 신청 가능한 개별 사업이라고 표시하지 않습니다.
기사 게시일은 `facts.sourcePublishedDate`에 날짜만 저장하고 시간대가 없으므로 `source_published_at`은 비워 둡니다.

각 crawl cycle은 API 호출 없이 기사 URL 하나만 요청하고 다른 링크나 미디어는 가져오지 않습니다.
HTTP 오류 또는 페이지 구조 변경에는 자동 재시도하지 않습니다.

```bash
uv run python -m crawler --dry-run --source korea-policy-news
uv run python -m crawler --save-local --source korea-policy-news
uv run python -m crawler --save-local --source korea-policy-news --every-six-hours
```

`--dry-run`은 결과를 출력만 합니다.
`--save-local`은 loopback PostgreSQL의 `crawler_posting_record`에 한 건을 upsert합니다.

`--every-six-hours`는 시작 직후 실행하고, 각 run이 끝난 뒤 6시간 기다려 다음 실행을 시작합니다.
Agent 프로세스가 계속 실행 중이어야 하며, 중지하려면 `Ctrl-C`를 누릅니다.
프로세스가 중단된 동안 실행은 없고, 다시 시작하면 즉시 한 번 실행한 뒤 6시간 간격을 다시 시작합니다.

기존 fixture 전용 `--dry-run --fixture`와 `--save-fixture --fixture` 동작은 유지합니다.

## 설정

실제 Backend 전송을 구현하는 출처에 연결할 때 다음 환경 변수를 사용합니다.

| 환경 변수 | 기본값 | 의미 |
|---|---:|---|
| `BACKEND_INGEST_URL` | 없음 | Backend가 확정한 후보 등록 URL |
| `BACKEND_AGENT_TOKEN` | 없음 | Agent 전용 Bearer 토큰 |
| `HTTP_TIMEOUT_SECONDS` | `10` | Backend·공식 페이지 요청 timeout 초 단위 |
| `BACKEND_MAX_BATCH_ITEMS` | `100` | 요청 묶음의 후보 수 상한. Backend 계약 확인 뒤 조정 |
| `POSTGRES_DATABASE_URL` | 없음 | `--save-fixture`·`--save-local`용 로컬 PostgreSQL URL. loopback IP만 허용 |

실제 인증값은 환경 변수 또는 배포 Secret으로만 전달합니다.

저장소·이미지·로그에는 인증값을 넣지 않습니다.

## 잠정 Backend 계약

현재 설계에서 제안한 `POST /api/internal/content-candidates/batch` 경로에 `runId`와 `candidates` 배열을 보냅니다.

각 후보는 `sourceCode`, `sourceItemId`, `sourceUrl`, 선택적인 원천 게시·수정 시각, `collectedAt`, `facts`를 가집니다.

제목·요약·게시 본문·검토 상태는 이 Agent가 보내지 않습니다.

Backend가 저장·중복 처리·운영자 검토·공개 게시를 담당합니다.

이 경로와 요청 형식, 묶음 크기는 아직 Backend와 확정하지 않은 제안입니다.

현재 클라이언트는 HTTP 성공 응답만 전송 성공으로 기록하며 후보별 승인·중복 결과를 해석하지 않습니다.

Backend가 `(sourceCode, sourceItemId)` 중복 요청을 멱등하게 처리하고 계약 테스트를 통과하기 전에는 실제 전송을 켜지 않습니다.

클라이언트는 POST를 자동 재시도하지 않습니다.

## 컨테이너

```bash
docker build -t dont-starvemz-crawling-agent:local .
docker run --rm dont-starvemz-crawling-agent:local --help
```

컨테이너는 root가 아닌 UID `10001`로 실행합니다.

운영 CronJob의 6시간 간격은 출처와 Backend의 실연동을 검증한 뒤 별도로 배포합니다.

## 이미지 CI와 GitOps PR

`dev`에서 `main`으로 향하는 PR은 `image-ci.yml`에서 Ruff, pytest, 이미지 갱신 스크립트 테스트와 Docker 이미지 빌드를 실행합니다.
이미지는 PR에서 게시하지 않으며 GitOps 자격 증명도 PR 워크플로에 전달하지 않습니다.
현재 Agent 저장소에는 필수 check를 강제하는 branch protection이 없으므로 검사 결과를 사람이 확인해야 합니다.

`main` push 후 `publish-image.yml`이 `ghcr.io/homeserver-paas/dont-starve-mz-crawling-agent:<source SHA 앞 7자리>` 이미지를 게시하고 digest를 받습니다.
이미지 게시가 끝난 뒤 GitOps `main`의 `apps/dont-starve-mz/kustomization.yaml`에 Agent 이미지의 `newTag`와 `digest`만 갱신하는 PR을 시도합니다.
GitOps `main`은 Argo CD가 추적하므로 이 PR은 자동 병합하지 않습니다.

이 자동화가 실제로 GitOps PR을 열려면 다음 선행 조건이 필요합니다.

- Agent 저장소의 Actions variable `GITOPS_APP_ID`와 secret `GITOPS_APP_PRIVATE_KEY`에 GitOps 저장소의 Contents·Pull requests 쓰기 권한을 가진 GitHub App 설치 정보를 설정해야 합니다. 현재 설정되지 않았으며 이 저장소에 키를 저장하지 않습니다.
- GitOps `main`에 `apps/dont-starve-mz/agent.yaml` Deployment와 `kustomization.yaml`의 `resources: - agent.yaml`, `images`의 `ghcr.io/homeserver-paas/dont-starve-mz-crawling-agent` 항목이 먼저 있어야 합니다. Deployment의 컨테이너 이미지는 이 이름을 태그 없이 사용해야 합니다. 현재 GitOps `main`에는 앱 경로 자체가 없고 GitOps `dev`에도 Agent Deployment가 없습니다. 누락 시 자동화는 임의의 Deployment를 생성하지 않고 실패합니다.
- GitOps의 필수 `head-is-dev` 검사는 현재 `main` 대상 Bot 브랜치 PR을 거부합니다. Agent 이미지 전용 브랜치 `chore/dont-starve-mz-agent-image-update`와 변경 파일을 제한하는 예외가 별도 GitOps PR로 먼저 병합되어야 합니다. 기존 ruleset을 우회하거나 수정하지 않습니다.
- GHCR 패키지 공개 여부와 Argo CD 동기화·Pod 상태는 별도 확인이 필요합니다. Agent의 로컬 PostgreSQL 저장 모드는 loopback 주소만 허용하므로, 이미지가 게시되더라도 이를 그대로 운영 DB에 연결할 수는 없습니다.

선행 조건이 없으면 이미지 게시와 GitOps PR 단계의 결과가 다를 수 있습니다. 특히 이미지를 게시했더라도 GitOps PR에 실패하면 배포 중인 버전은 바뀌지 않습니다.
GitOps PR을 병합한 뒤 문제가 생기면 image tag·digest 변경 commit을 revert하고 Argo CD 및 Pod 상태를 확인합니다.
