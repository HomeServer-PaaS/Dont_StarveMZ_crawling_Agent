# 굶지마 MZ 절약 정보 크롤링 Agent

공식 출처의 절약 정보를 검증된 공통 후보 형식으로 바꾸어 Web Backend에 전달하는 결정적 배치 프로그램입니다.

## 현재 구현 범위

- Python 3.14 프로젝트 설정과 잠금 파일을 사용합니다.
- 공통 후보 모델은 출처 ID, 원문 URL, 수집 시각, 확인된 사실을 검증합니다.
- 출처 어댑터별 오류를 분리하고 실행별 결과를 JSON 한 줄로 출력합니다.
- `--dry-run --fixture`는 합성 후보를 검증하지만 Backend에 전송하지 않습니다.
- Backend HTTP 전송 경계는 테스트용 모의 응답으로 검증합니다.
- 실제 정책·통신사·카드사 출처 어댑터와 Kubernetes CronJob은 아직 연결하지 않았습니다.

온통청년 공식 안내에서 목록 요청 주소와 XML 응답은 확인했지만, 실제 응답 필드·요청 한도·데이터 재사용 조건은 확인하지 못했습니다.

이 항목을 확인하고 인증키가 승인되기 전에는 출처를 호출하지 않습니다.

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

Fixture 실행은 `DRY_RUN_FIXTURE` 출처 코드만 허용하고 Backend 요청을 하지 않습니다.

실행 로그에는 실행 ID, 출처 코드, 건수, 상태, 오류 종류만 기록합니다.

Fixture 경로 없이 실행하면 활성화된 검증 출처가 없다는 이유로 종료 코드 `2`를 반환합니다.

## 설정

실제 Backend 전송을 구현하는 출처에 연결할 때 다음 환경 변수를 사용합니다.

| 환경 변수 | 기본값 | 의미 |
|---|---:|---|
| `BACKEND_INGEST_URL` | 없음 | Backend가 확정한 후보 등록 URL |
| `BACKEND_AGENT_TOKEN` | 없음 | Agent 전용 Bearer 토큰 |
| `HTTP_TIMEOUT_SECONDS` | `10` | Backend 요청 timeout 초 단위 |
| `BACKEND_MAX_BATCH_ITEMS` | `100` | 요청 묶음의 후보 수 상한. Backend 계약 확인 뒤 조정 |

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
