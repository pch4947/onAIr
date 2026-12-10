# 엔진 ↔ 백엔드 통신 계약

- **계약 v2 사용 중 (2026-11-15, #157)**: 운영은 v2로 주고받는다. 1~9장은 v1과 공통 규칙, **10장**은 v2에서 바뀐 것이다. 둘이 다르면 10장이 맞다. 받는 쪽은 v1도 계속 받는다(10.10절).
- 상태: 하트비트 `engine.health`(3.1.1), 오디오 정리(5.1), 위치 삽입(10.9), voice design(10.12)만 미구현이다. 나머지는 양쪽에 구현했고 항목별 상태는 각 표에 있다. 이미 구현된 필드나 의미를 바꿀 때는 `contract_version`을 올린다.
- **결정 (2026-09-20, 확인 1)**
  - **흐름은 Redis Streams** — 세그먼트 제출, 요청 전달, 상태 통보, 스테이션 수명주기
  - **관측도 Redis 푸시가 기본** — 엔진이 `engine.health` 하트비트로 상태를 밀어주고, 백엔드가 그 값으로 운영자 콘솔(F-14)을 구성한다 (설계 문서 5.3의 원래 방향)
  - **조회 REST는 푸시로 감당이 안 되는 것만** (6장). 엔진은 이 API 한정으로 포트를 하나 연다
  - **오디오는 공유 파일시스템 경로** — 페이로드에는 `audio_ref`만 싣는다
- **결정 (2026-10-08, 팀 회의)**
  - `station.created`는 persona **본문을 통째로** 싣는다 (3.3절)
  - persona 저장소는 **백엔드 신규 DB** — 엔진은 저장하지 않고, 받은 페이로드를 계측 기록에 사본으로 남긴다
  - 호스트 입력 폼 → persona 변환은 **엔진**이 LLM으로 한다 (6.2절 REST)
  - 송출 기준 시점은 **`PUBLISHED`** ([context-memory.md](context-memory.md) 3.1절)
  - 음원은 카탈로그가 아니라 **YouTube 재생** (기획서 F-34) — 곡 정보는 백엔드가 엔진에 알려준다 (3.4절)
  - 9장 미결 사항 11개는 엔진 측 제안대로 확정
- 엔진 구현: `apps/engine/src/onair_engine/transport.py`의 `RedisTransport`
- 근거: 노션 "백엔드→엔진" API 표, [ENGINE_ARCHITECTURE.md](ENGINE_ARCHITECTURE.md) 5·6장, [persona.md](persona.md)

## 1. 스트림

| 스트림 | 방향 | 생산자 | 소비 그룹 |
|---|---|---|---|
| `engine:{station_id}:out` | 엔진 → 백엔드 | 엔진 | `backend` (백엔드가 기동 시 `MKSTREAM`으로 생성 — 구현됨) |
| `engine:{station_id}:in` | 백엔드 → 엔진 | 백엔드 | `engine` (엔진이 구독 시작 시 `MKSTREAM`으로 생성) |
| `engine:control` | 백엔드 → 엔진 | 백엔드 | `engine` — `station.created` 전용. 엔진이 구독 시작 시 `MKSTREAM`으로 생성 (`onair-engine --serve`) — 구현됨 |

엔진은 `XADD ... MAXLEN ~ 10000`으로 발행한다. 백엔드도 `:in`에 같은 상한을 권장한다.

## 2. 메시지 envelope

스트림 엔트리의 필드는 모두 문자열이다.

| 필드 | 예 | 설명 |
|---|---|---|
| `type` | `segment.submitted` | 이벤트 종류 (3장) |
| `contract_version` | `1` | 이 문서의 버전 |
| `event_id` | `evt_3f2a9c1b04de` | 발행자가 발급하는 멱등 키 |
| `station_id` | `st_local_dev` | 스트림 이름과 같은 값 (검증용) |
| `at` | `1789496813.249` | 발행 시각, **Unix 초(소수점 포함)** — 페이로드 안의 시각 필드도 같은 형식 (결정 2026-10-08) |
| `payload` | `{"id": "seg_..."}` | 이벤트별 본문, JSON 문자열 |

## 3. 이벤트

### 3.1 엔진 → 백엔드 (`:out`)

| type | payload | 상태 |
|---|---|---|
| `segment.submitted` | `SegmentSubmission` (설계 문서 5.1) | 구현 |
| `request.state` | `{"request_id", "state"}` — state: `screened` `queued` `generating` `generated` `rejected` `expired` `cancelled` | 구현 (v2 값은 10.4절, `cancelled`는 3.2 `request.cancelled`). `expired`는 창이 지나도록 선택되지 못했거나 방송이 끝난 입력의 종결 상태 — 기존 값의 의미가 바뀌지 않아 `contract_version`은 1 그대로 (#157) |
| `engine.health` | 3.1.1 참고 — 운영자 콘솔이 쓰는 스테이션 현재 상태 | 미구현 |
| `corner.changed` · `vote.open` · `track.suggest` | 10.7절, 10.8절, 3.4절 | 구현 (엔진 설정으로 켠다) |
| `station.started` | `{"topic"}` — 검증 통과, ack 사전 렌더링 완료. 첫 세그먼트가 곧 나온다. `topic`은 이 방송의 확정된 주제(호스트가 비웠으면 엔진이 생성한 값) — 백엔드는 이 주제로 게시판 사연 후보를 고른다 (3.5절) | 구현 (호스트가 비운 주제는 아직 컨셉을 그대로 쓴다 — LLM 생성은 오프닝 코너 작업에서) |
| `station.rejected` | `{"reason": "invalid_payload"\|"unknown_voice"\|"llm_unavailable"\|"tts_unavailable", "detail"}` — 방송을 시작하지 않았다. `detail`은 사람이 읽는 원인 (예: `persona.examples: List should have at most 5 items after validation, not 6`). `tts_unavailable`은 TTS 키 누락·보이스 목록 조회 실패·ack 사전 렌더링 실패 (#55에서 추가 — 양쪽 구현 전이라 v1 안에서 확정) | 구현 |

`segment.submitted` payload 예:

```json
{
  "id": "seg_9be9401b85d7",
  "station_id": "st_local_dev",
  "audio_ref": "st_local_dev/seg_9be9401b85d7.mp3",
  "duration_ms": 5496,
  "corner_type": "filler",
  "kind": "filler",
  "priority": 50,
  "reorderable": true,
  "request_ref": null,
  "music_ref": null,
  "created_at": 1789496813.26
}
```

- `music_ref`: 이 멘트 **바로 다음에** 틀 곡의 `track_ref` (3.4절). 곡 소개가 아니면 `null`.
- `request_ref`: 이 멘트가 반영한 요청의 `request_id` 또는 게시판 사연의 `story_id` (3.5절). 해당 없으면 `null`.

### 3.1.1 `engine.health` 하트비트

스테이션마다 **5초마다** 발행한다 (결정 2026-10-08). 운영자 콘솔이 필요로 하는 값은 이 하나로 충족시키고, 백엔드는 마지막 값만 들고 있으면 된다.

```json
{
  "buffer_sec": 33.9,
  "inflight_generations": 1,
  "pending_requests": 2,
  "recent_latency_p95_ms": 2310,
  "order_position": 3,
  "next_slot": "filler",
  "policy_name": "naive_fifo",
  "recent_decisions": {"generate": 12, "wait": 43}
}
```

- **작고 자주 바뀌는 값만 싣는다.** 러닝오더 슬롯 배열·정책 파라미터처럼 거의 고정인 값은 `station.created` 시점에 백엔드가 이미 알고 있으므로 매번 보내지 않고, 위치(`order_position`)와 이름만 보낸다.
- **결정 로그 원본은 싣지 않는다.** `recent_decisions`는 직전 주기의 action별 건수 요약이다. 원본이 필요한 순간에만 REST로 조회한다(6장).
- 운영자 콘솔 화면이 확정되면 필드를 더할 수 있다. 필드 **추가**는 `contract_version`을 올리지 않는다 — 백엔드는 모르는 필드를 무시한다.

> **왜 결정 로그를 푸시하지 않는가 (실측 근거)**
> 엔진은 대기 중에도 0.5초마다 정책 판단을 기록한다 — 실측 **초당 1.2~2.1건, 한 건 평균 298바이트**. 스테이션 하나가 1시간 방송하면 약 5,400건(약 2MB)으로, 세그먼트 제출(시간당 300~600건)보다 10배 이상 많다.
> `MAXLEN ~10000`인 스트림에 함께 실으면 보존 구간이 **약 하루치에서 약 2시간치로** 줄어, 백엔드가 잠시 멈췄다 복귀할 때 세그먼트가 먼저 잘려나갈 위험이 생긴다.
> 또한 결정 스냅샷(`ScheduleContext`)은 정책 실험을 하며 계속 바뀌는 값이다. 계약에 넣으면 필드 하나 바꿀 때마다 `contract_version`을 올려야 하므로, 엔진 SQLite(설계 문서 7장)를 원천으로 두고 조회 창구만 연다.

### 3.2 백엔드 → 엔진 (`:in`, `station.created`만 `engine:control`)

| type | payload | 엔진 동작 | 상태 |
|---|---|---|---|
| `request.arrived` | `{"request_id", "kind": "story"\|"mood"\|"song", "body", "requester_ref", "track"?}` — `track`은 `kind: "song"`일 때만 (3.4절) | L0 검사(`body`만) 후 요청 큐 적재. **request_id는 백엔드 발급값을 그대로 쓴다** — 이후 `request.state`가 같은 id로 나간다. envelope `at`이 `request_max_age_sec`(기본 600초 `[예시]`)보다 오래됐으면 답하지 않고 `rejected`로 종결한다 — 엔진이 입력 스트림을 처음부터 읽어 꺼져 있던 동안의 예전 요청이 재기동 때 몰려오기 때문 (#61) | 구현 (`song`은 미구현) |
| `request.cancelled` | `{"request_id", "reason": "listener"\|"operator"}` | `queued`면 큐에서 빼고 `cancelled` 통보. `generating`이면 생성은 끝까지 하되 결과를 버리고 `cancelled` 통보. 이미 제출했으면(`generated`) 엔진은 아무것도 하지 않는다 — 제출된 세그먼트를 빼는 것은 백엔드 몫 | 엔진 구현(#167). 백엔드 상태 값에 `cancelled`가 없어 계측에만 남기고, 백엔드는 아직 이 이벤트를 보내지 않는다 |
| `station.created` | 3.3절 | EngineManager가 StationEngine 기동, ack 캐시 사전 렌더링 → `station.started` 또는 `station.rejected`. 같은 `station_id`가 다시 오면(재전달) 무시한다 | 구현 |
| `station.closed` | `{"reason": "normal"\|"operator_stop"}` | 진행 중 생성 취소, 계측 플러시 후 인스턴스 종료 | 구현 (`reason`은 아직 미사용) |
| `track.queued` | 3.4절 — 다음에 틀 곡 정보 | 다음 곡으로 기억해 두고, 클락이 곡 소개에 오면 소개 멘트 생성 (`music_ref`로 그 곡 지정) | 구현 |
| `track.started` | 3.4절 — 곡 재생 시작 | 곡이 끝나는 시각을 버퍼 계산에 반영 | 구현 |
| `track.skip` · `track.suggest_failed` | 3.4절 — 곡 넘기기, DJ 선곡 실패 | 3.4절 | 구현 (#405, #295) |
| `segment.started` · `vote.result` | 10.6절, 10.8절 | 10.6절, 10.8절 | 구현 (#157, #279) |
| `board.story` | 3.5절 — 게시판 사연 후보 | L0 검사 후 사연 풀에 적재, 사연 코너가 고른다 | 구현 (엔진 #167, 백엔드 #169) |
| `board.story.withdrawn` | 3.5절 — `{"story_id"}` 다른 방에서 읽혔거나 삭제된 사연 | 사연 풀에서 뺀다 (이미 생성 중이면 결과를 버린다) | 구현 (엔진 #167, 백엔드 #169·#161) |
| `backpressure` | `{"d_total_ms", "threshold_ms", "severity"}` | `d_total_ms`를 엔진 버퍼 계산의 기준으로 쓴다 — 보고 시각 이후 흐른 시간만큼 빼고, 그 뒤 엔진이 제출한 분량을 더한다. `target_buffer_sec` 이상이면 생성을 쉰다. 30초 넘게 보고가 없으면 엔진 자체 추정으로 돌아간다. `severity`가 `low`·`critical`이면 `ScheduleContext.backpressure`를 켠다 (#61) | 구현 (filler 우선·요청 보류 같은 정책 반영은 정책 A/B/C에서) |
| `state.transition` | `{"segment_id", "state": "MIXING"\|"PUBLISHED"\|"PLAYED", "at"}` | 재배치 가능 집합에서 제거, 계측 기록. **`PUBLISHED`를 받은 멘트만 "송출됨"으로 기억에 넣는다** (결정 2026-10-08) | 구현 — `PUBLISHED`만 쓴다(송출된 대본을 `aired_log`에 기록). 재생 시작은 `segment.started`로 확정한다 |
| `corner.skip` | `{"corner"}` — 형식 파일의 코너 키 (`topic_talk`, `text_corner`, `music_intro` 등). 테스트 화면의 코너 버튼 (백엔드 #206) | 지금 코너를 끝내고 다음 차례에 고른 코너로 들어간다. 그 뒤는 원래 순환으로 이어진다. 아직 제출하지 않은 멘트(생성 중인 것 포함)는 내보내지 않고 곡과 입력을 되돌린다. 진입 조건을 못 채우면(문자 0건, 다음 곡 없음) 평소처럼 대체 코너로 가거나 건너뛰고 순환을 잇는다. 형식에 없는 코너, 오프닝·엔딩, 엔딩이 시작된 뒤의 요청은 무시한다. 응답 이벤트는 없다 — 결과는 이벤트 로그(6.1절)의 `코너 변경 요청 · …`, `코너 변경 무시 · … (사유)`와 `corner.changed`로 보인다 | 구현 (#259) |
| `segment.discarded` | `{"segment_ids": [...]}` — 백엔드가 대기열에서 빼 재생하지 않을 세그먼트. `corner.skip`과 함께 보낼 때는 **먼저** 보낸다 | 그 세그먼트가 인용한 입력을 되돌리고(채팅은 후보 풀, 문자는 받은편지함, 사연은 사연 풀 — `request.state`는 `queued`로 돌아간다), 길이를 버퍼 계산과 송출 위치 추정에서 뺀다. 곡 소개(`music_ref`)였으면 그 곡을 다음 곡 소개 차례로 되돌리고 같은 `music_ref`로 다시 제출한다 — **백엔드는 버린 곡 소개가 잡아 둔 곡 예약을 풀어야 한다** (아래). `corner.changed`가 가리킨 세그먼트였으면 다음 세그먼트에서 다시 알린다. 모르는 id와 이미 재생을 시작한 세그먼트는 무시한다 | 구현 (#259) |
| `station.persona_changed` | `{"persona"}` — `station.created`의 `persona`와 같은 구조(목소리 포함, 백엔드가 새 `persona_id` 발급). 테스트 화면의 페르소나 버튼 (백엔드 #270). 아직 송출하지 않은 멘트는 `segment.discarded`로 **먼저** 보낸다 | 방 생성 때와 같은 기준(형식, 보이스 목록, 안전 규칙 L0)으로 검사한 뒤, 이후 대본과 TTS 목소리에 새 페르소나를 쓴다. 아직 제출하지 않은 멘트(생성 중인 것 포함)는 이전 DJ의 것이라 내보내지 않고 입력과 곡을 되돌린다. 하던 말 코너는 새 DJ가 처음부터 다시 하고, 곡 소개는 다시 하지 않는다(곡은 다음 곡 차례에 나온다). 연결 멘트(glue)는 뒤에서 새 목소리로 다시 합성하고, 끝날 때까지는 연결 멘트 없이 코너에 들어간다. 주제·남은 시간·순환 차례·방송된 내용 기억은 그대로다. **걸리면 바꾸지 않고 이전 페르소나로 계속 방송한다** — 응답 이벤트는 두지 않고 엔진 이벤트 로그(6.1절)에 `페르소나 전환 거절 · 사유`를 남긴다 (아래). `persona_id`가 없으면 거절하고, 지금 페르소나와 같은 `persona_id`가 다시 오면(재전달) 무시한다 | 구현 (백엔드 #270, 엔진 #261) |
| `station.format_changed` | `{"format", "corners"?, "news_sections"?}` — 필드 뜻과 제한은 `station.created`(3.3절)와 같다. 생략하면 엔진 기본값. 테스트 화면의 스테이션 버튼 (백엔드 #272). 아직 송출하지 않은 멘트는 `segment.discarded`로 **먼저** 보낸다. 토크(사연 코너 포함)로 바뀌면 그 뒤에 아직 보내지 않은 `board.story`가 이어질 수 있다 | 방 생성 때와 같은 기준(형식 파일, 코너, 분야)으로 검사한 뒤, 오프닝 없이 새 형식의 순환으로 들어간다(음악은 아티스트 이야기부터). 아직 제출하지 않은 멘트(생성 중인 것 포함)는 내보내지 않고 입력과 곡을 되돌린다. 페르소나·주제·남은 시간·방송 기억은 유지한다. 새로 오는 입력은 새 형식의 계약으로 받고(뉴스는 반영하지 않는다), **쌓여 있던 입력은 그대로 둔다** — 문자·사연·신청곡은 그것을 읽는 형식으로 돌아오면 쓰이고 채팅은 인용 창이 지나면 만료된다. `board.story`는 형식과 상관없이 받아 사연 풀에 둔다. 뉴스면 기사 수집을 시작하고 첫 수집을 최대 8초 기다린다. 연결 멘트(glue)는 새 형식의 문구로 뒤에서 다시 합성한다. 첫 코너의 `corner.changed`로 화면 안내가 바뀐다(10.7절의 `format`). 걸리면 바꾸지 않고 엔진 이벤트 로그에 `형식 전환 거절 · 사유`를 남긴다. 지금과 같은 형식·코너·분야가 다시 오면(재전달) 무시한다 | 구현 (백엔드 #272, 엔진 #260). `news_sections`로 확정 (PR #273) |

**페르소나를 거절할 때 (#261)**: 백엔드는 이벤트를 보내기 전에 방송 기록의 페르소나를 바꾸므로, 엔진이 거절하면 화면의 DJ 이름과 방송이 어긋난다. 테스트 화면의 버튼은 고정 프리셋만 보내므로 응답 이벤트를 두지 않았다(PR #271 답글, 2026-11-14). 거절 사유는 형식 오류(`invalid_payload`), 보이스 목록에 없는 목소리(`unknown_voice`), 보이스 목록 조회·TTS 준비 실패(`tts_unavailable`), 안전 규칙에 걸린 문구(`unsafe_persona`)다. 형식과 안전 규칙은 기록을 바꾸기 전에 `POST /v1/personas/check`(6.2절)로 미리 걸러 낼 수 있다. 실제 호스트 기능으로 넓힐 때는 `station.persona_rejected {persona_id, reason, detail}`를 추가해 백엔드가 기록을 되돌리게 한다 `[확정 전]`.

**곡 소개를 버릴 때**: 곡 소개 세그먼트는 제출될 때 곡을 예약한다(`track-plan`의 `frozen`, `intro-tracks`). 백엔드가 아직 송출하지 않은 곡 소개를 버리면(코너·페르소나·형식 버튼) 대기열에서 빼면서 그 소개의 예약도 함께 푼다(#274). 곡은 대기열에 남고, 엔진이 다음 곡 소개 차례에 같은 곡을 다시 소개하면 그때 다시 예약된다. 예약이 풀린 곡은 남은 분량(`backpressure`의 `d_total_ms`)에서도 빠진다. 곡 소개 모드(`ONAIR_TRACK_INTRO_ENABLED=1`)에만 해당한다.

**테스트 방송에서 재생 중인 조각을 끊을 때 (#314)**: 테스트 방송(백엔드 #306의 `test` 표시)에서 코너·페르소나·형식 버튼을 누르면 백엔드는 재생 중인 멘트·곡을 다음 HLS 조각 경계(최대 4초)에서 끊고, 인코딩해 둔 다음 멘트도 `segment.discarded`에 넣어 버린다. 새 이벤트는 없다 — 끊긴 조각은 `segment.started`가 이미 나갔고 `state.transition`(`PUBLISHED`·`PLAYED`)이 `duration_ms`보다 일찍 온다. 끊긴 곡은 재생된 것으로 치고 대기열로 돌려보내지 않는다. 이미 인코딩한 곡은 끊지 않고 튼다. 실제 방송에서는 끊지 않는다. 엔진 쪽 확인(송출 위치 추정, 소개가 끝난 곡)은 #314에서 진행 중이다.

상태 전이를 여러 건 보낼 때 **일괄 전용 이벤트는 두지 않는다.** 스트림에 엔트리를 연달아 `XADD`하면 된다.

### 3.3 `station.created` 페이로드

호스트가 방을 만들면 백엔드가 `engine:control`에 넣는 메시지다. 엔진은 이 메시지 하나로 그 방의 DJ를 만들고 방송을 시작한다. envelope은 2장과 같고, `station_id`는 새 방의 ID다. `persona`는 방 생성 화면에서 엔진이 만든 초안(6.2절)을 호스트가 고르고 고친 결과이고, 백엔드 DB에 저장된 값 그대로다. 제한 수치는 `[예시]`다.

```json
{
  "broadcast_minutes": 60,
  "first_song": {"track_ref": "yt:dQw4w9WgXcQ", "title": "밤편지", "artist": "아이유", "duration_ms": 253000},
  "topic": "시험 기간을 버티는 나만의 방법",
  "persona": {
    "persona_id": "psn_7c1e",
    "style": {"formality": "polite", "energy": "low", "humor": "rare"},
    "music_taste": ["발라드", "어쿠스틱"],
    "voice": "<보이스 ID>",
    "dj_name": "새벽",
    "concept": "심야 스터디 라디오",
    "tone": "차분하고 따뜻한 존댓말. 말수가 적고 문장이 짧다",
    "examples": [
      "새벽 한 시가 넘었네요. 아직 책상 앞에 계신 분들, 어깨 한 번 내려놓고 갈게요.",
      "오늘 분량을 다 못 끝내도 괜찮아요. 여기까지 온 것도 꽤 멀리 온 거예요.",
      "졸리면 물 한 잔이요. 저도 지금 한 잔 따라 놨어요."
    ],
    "forbidden": ["큰 소리로 감탄하거나 텐션을 올리기", "공부를 더 하라고 다그치기"],
    "signature_phrases": ["천천히 가요"]
  },
  "policy": "naive_fifo"
}
```

로컬에서 백엔드 대신 넣어 보기 — 엔진은 `onair-engine --transport redis --serve`로 띄운다. `voice`는 `onair-engine --list-voices`의 ID로 바꾼다 (`pipeline.tts: dummy`면 보이스를 검사하지 않는다):

```powershell
wsl redis-cli XADD engine:control '*' type station.created contract_version 1 event_id evt_demo2 station_id st_8f2a at 1789500000 payload '{"broadcast_minutes":30,"persona":{"persona_id":"psn_demo","style":{"formality":"polite","energy":"low","humor":"rare"},"voice":"<보이스 ID>","dj_name":"새벽","concept":"심야 스터디 라디오","tone":"차분하고 따뜻한 존댓말","examples":["새벽 한 시가 넘었네요.","오늘 분량을 다 못 끝내도 괜찮아요.","졸리면 물 한 잔이요."]}}'
wsl redis-cli XRANGE engine:st_8f2a:out - + COUNT 3   # station.started 또는 station.rejected
```

#### 필드

| 필드 | 타입 | 필수 | 없을 때 | 제한 `[예시]` | 엔진이 쓰는 곳 |
|---|---|---|---|---|---|
| `broadcast_minutes` | 정수 | O | — | 30~60 (MVP, 결정 2026-10-08) | 방송 종료 시각, 러닝오더 시간 배분 |
| `first_song` | 곡 정보 (3.4절 `track`) | | 오프닝 곡 없이 바로 오프닝 멘트 | | 방송 시작과 함께 백엔드가 튼다. 엔진은 그동안 오프닝 멘트를 만든다 |
| `topic` | 문자열 | | 엔진이 컨셉에서 생성 | 1~60자 | 오늘의 주제 소개·주제 코너 |
| `persona.persona_id` | 문자열 | O | — | 64자 | 백엔드 DB의 persona ID. 계측 기록에 남긴다 |
| `persona.style.formality` | `polite`\|`casual` | O | — | | 말투 고정, 평가 시 말투 이탈 검사 |
| `persona.style.energy` | `low`\|`mid`\|`high` | O | — | | 말투 |
| `persona.style.humor` | `rare`\|`some`\|`often` | O | — | | 말투 |
| `persona.music_taste` | 문자열 배열 | | `[]` | 0~3개, 고정 장르 목록 중에서 | 곡 소개 멘트의 취향 표현 |
| `persona.voice` | 문자열 | O | — | 엔진 TTS 제공자의 보이스 ID 중에서 — 운영은 **Gemini**(#153, 10.12절) | TTS 어댑터, ack 사전 렌더링 |
| `persona.dj_name` | 문자열 | O | — | 1~20자 | 시스템 프롬프트 정체성 |
| `persona.concept` | 문자열 | O | — | 1~60자 | 시스템 프롬프트 정체성 |
| `persona.tone` | 문자열 | O | — | 1~100자 | 시스템 프롬프트 말투 |
| `persona.examples` | 문자열 배열 | O | — | 3~5개, 각 150자 | 말투 예시 — 말투를 가장 강하게 고정한다 |
| `persona.forbidden` | 문자열 배열 | | `[]` | 0~10개, 각 50자 | 시스템 프롬프트 금지 사항 |
| `persona.signature_phrases` | 문자열 배열 | | `[]` | 0~3개, 각 30자 | 입버릇 (가끔만 쓰도록 지시) |
| `policy` | 문자열 | | `naive_fifo` | 현재 `naive_fifo`만 | 편성 정책 선택. 코너별 정책 대응표는 [persona.md](persona.md) 8.1절 — 확정 시 객체로 확장 |

- 스키마는 **Pydantic 모델 하나**로 정의하고 백엔드와 엔진이 같이 쓴다 (결정 2026-10-08, [persona.md](persona.md) 2.3절). 이 표가 그 모델의 명세다 — 구현: [packages/onair_schema](../packages/onair_schema/) `StationCreated`·`Persona`.
- **목록은 JSON 배열만** 받는다. 문자열 하나로 오면 거부한다 (한 글자씩 예시로 쪼개지는 사고 방지).
- **필드 이름은 엔진 코드 기준**(`dj_name` 등)이다. 엔진 구현·테스트가 이 이름을 쓴다.
- `running_order`·행동 층(`behavior`)은 v1에 넣지 않는다. 러닝오더는 엔진이 `broadcast_minutes`로 만들고([ENGINE_ARCHITECTURE.md](ENGINE_ARCHITECTURE.md) 4.3절), 정책 A/B/C가 확정되면 필드를 추가하고 `contract_version`을 올린다.
- 엔진은 이 페이로드를 받은 그대로 계측 DB에 남긴다 — 방송 시점의 persona 사본([persona.md](persona.md) 9.4절)이다. 백엔드 DB의 persona가 나중에 바뀌어도 이 방송의 기록은 그대로다.
- 검증에 실패하면 방송을 시작하지 않고 `station.rejected`를 보낸다 (3.1절).

### 3.4 곡 (YouTube 재생, 결정 2026-10-08)

곡을 고르고 재생하는 것은 **백엔드**다 (F-34). 엔진은 곡을 고르지 않고, 백엔드가 알려준 곡을 소개하는 멘트만 만든다. 그래서 엔진의 곡 카탈로그(`catalog.py`)는 로컬 개발·테스트용 더미로만 남는다.

**곡 정보 (`track`)** — 아래 이벤트들과 `first_song`, `request.arrived`(`kind: "song"`)에 같은 형식으로 들어간다.

```json
{"track_ref": "yt:dQw4w9WgXcQ", "title": "밤편지", "artist": "아이유", "duration_ms": 253000}
```

| 필드 | 설명 |
|---|---|
| `track_ref` | 곡 식별자. YouTube 영상이면 `yt:{video_id}` |
| `title`, `artist` | YouTube 메타데이터에서 백엔드가 채운다 (`artist`는 채널명일 수 있음). **외부 텍스트이므로 엔진은 데이터 블록으로만 프롬프트에 넣는다** |
| `duration_ms` | 실제로 나갈 오디오의 길이 — 백엔드가 변환한 MP3를 잰 값이다(#339). 엔진의 버퍼·시간 계산에 쓴다 |

**이벤트** (`:in`)

| type | payload | 의미 |
|---|---|---|
| `track.queued` | `{"track": {...}, "source": "playlist"\|"request"\|"vote", "request_id"?}` | 다음에 틀 곡. 백엔드는 **다음 곡을 항상 하나 미리 정해 둔다** — 첫 곡이 시작될 때, 그리고 곡이 시작될 때마다(`track.started` 직후) 그다음 곡을 보낸다. 새 `track.queued`는 이전 것을 대체한다 |

현재 신청곡 등록 경로에서는 음원 큐와 `song_request` 표시 기록을 함께 저장하고,
`track.queued`에 신청자 `nickname`과 `request_id`를 전달한다. 엔진은 닉네임을 L0 검사한 뒤
곡 소개의 데이터 블록에 넣고, 음악 세그먼트의 방송 상태로 신청 기록을 갱신한다.
엔진은 `request.arrived`(`kind: song_request`)의 한마디를 `request_id`별로 보관했다가, 같은 id의
`track.queued`가 오면 곡 소개에 넣는다(#167). 백엔드는 한마디가 있을 때만, `track.queued`보다 먼저 이 `request.arrived`를 보낸다(#140).
| `track.started` | `{"track_ref", "started_at"}` | 곡 재생이 시작됐다. 엔진은 `started_at + duration_ms`를 곡 종료 예상 시각으로 쓴다 |
| `track.skip` | `{"track_ref"}` | 청취자 투표로 지금 나오는 곡을 넘긴다(#405). 아래 "곡 넘기기" |

**곡 넘기기** (#405, 2026-12-01 결정 — 백엔드·엔진 구현)

- 청취자가 지금 나오는 곡의 "넘기기"를 누른다. 지금 듣는 사람(시청자 수 집계) 절반 이상(올림, 최소 1)이 누르거나 방장이 누르면 넘긴다. 한 곡에 한 사람 한 표, 곡 시작 5초 뒤부터 끝나기 30초 전까지(청취자가 듣는 시각 기준).
- 기준을 넘으면 백엔드가 `track.skip`을 보낸다. **엔진은 곡 뒤 멘트를 곡이 끝나기 30초 전까지 기다리지 않고 바로 만들어 제출한다** — 그 멘트는 청취자들이 곡을 넘겼다는 것을 안다.
- 백엔드는 곡이 아닌 멘트가 대기열에 오면 곡을 HLS 조각 경계에서 끊고 그 멘트를 튼다(시험 방송의 즉시 끊기와 같은 경로, #314). `ONAIR_SKIP_WAIT_SECONDS`(기본 25초) 안에 오지 않으면 그냥 끊는다 — 엔진은 백엔드의 남은 분량(backpressure)으로 곡이 일찍 끝난 것을 안다(#337).
- 끊은 곡은 `segment.started`·상태 통보가 보통 곡과 같다 — 나간 조각까지 방송된 것으로 친다. 따로 오는 이벤트는 없다.
- `track.skip`을 모르는 엔진은 기록만 하고 무시한다(`EVENT_IGNORED`). 그때는 기다리는 시간만큼 늦게 끊기고, 끊은 뒤 멘트가 준비될 때까지 무음이 난다.
- **엔진이 하는 일** — 그 곡이 지금 나가고 있으면 지금 끝난 것으로 고친다. 남은 길이는 버린 세그먼트(`segment.discarded`)처럼 버퍼와 방송 시간 계산에서 빼고, 뒤 항목의 송출 위치 추정을 당긴다. 곧바로 곡 뒤 멘트(곡 마무리 또는 곡 뒤 첫 이야기)를 만들며, 그 멘트는 곡을 넘겼다는 것을 짧게 받고 곡의 감상은 말하지 않는다. 백엔드가 끊기 전에 보낸 남은 분량에는 그 곡의 나머지가 들어 있으므로, 곡 뒤의 세그먼트가 들리기 시작하거나(`segment.started`) 다음 곡이 시작될 때까지(최대 60초) 그 몫을 빼고 읽는다. 곡이 이미 끝났거나 모르는 곡, 재전달이면 패널에 적기만 한다. 곡 뒤 멘트를 이미 만들어 둔 뒤에 넘기면 백엔드가 바로 끊고, 그 멘트는 넘겼다는 것을 모른다.

**역할 나눔** — **어떤 곡**을 틀지는 백엔드가, **언제** 틀지는 엔진 러닝오더가 정한다.

```
백엔드: 다음 곡을 미리 정해 둠 ── track.queued ──→ 엔진: 기억해 둠
엔진: 러닝오더가 음악 칸에 오면 곡 소개 멘트 생성
엔진: segment.submitted (music_ref = track_ref) ──→ 백엔드: 소개 멘트 재생 → 바로 그 곡 재생
백엔드: track.started ──→ 엔진: 곡 끝나는 시각까지 다음 멘트 준비 / 백엔드는 그다음 곡을 track.queued
```

- **첫 곡**(`first_song`)은 예외다. 방송 시작과 함께 백엔드가 소개 없이 바로 튼다. 엔진은 그동안 오프닝 멘트를 만들고, 오프닝에서 "방금 들으신 곡"으로 소개한다 ([ENGINE_ARCHITECTURE.md](ENGINE_ARCHITECTURE.md) 4.3절).
- **대체 규칙** — 신청곡·투표 결과처럼 새 곡이 끼어들면 백엔드는 새 `track.queued`를 보낸다. 다만 엔진이 이미 이전 곡의 소개 멘트를 제출했다면(`music_ref`가 실린 `segment.submitted`를 받았다면) 백엔드는 그 곡을 먼저 틀고, 새 곡은 그다음으로 미룬다 — DJ가 소개한 곡과 실제 곡이 달라지면 안 된다.
- 소개 멘트 생성이 실패하면 엔진은 사전 렌더해 둔 짧은 고정 문구("이어서 한 곡 듣고 올게요" 류)에 `music_ref`를 실어 보낸다 — 곡 재생이 멘트 실패에 막히지 않게 한다 (구현 항목).
- **신청곡 (결정 2026-10-08)** — 사연과 분리된 **신청곡 전용 폼**으로 받는다.

  | 필드 | 필수 | 용도 |
  |---|---|---|
  | 곡 제목 | O | YouTube 검색어 |
  | 아티스트 | | 검색 정확도 — 커버·라이브·동명곡 오탐을 줄인다 |
  | 링크 | | 있으면 검색과 고르기를 건너뛴다 |
  | 한마디 | | DJ가 곡 소개 때 언급한다 → `request.arrived`의 `body` |

  1. 링크가 없으면 백엔드가 제목(+아티스트)으로 YouTube를 검색해 **상위 3개 `[예시]`를 청취자에게 보여주고 고르게** 한다.
  1-1. **신청곡 판정 (#301)** — 음원을 받기 전에 엔진에 그 곡이 방의 장르·분위기에 어울리는지 묻는다(6.4절). 어울리지 않으면 대기열에 넣지 않고 신청 화면에 알린다. 엔진이 답하지 않으면 통과시킨다. (구현됨 — 백엔드 #319, 프론트 #317. 6.4절 구현 상태)
  2. 백엔드가 고른 영상을 곡 정보로 풀어 거른다 — 10분 `[예시]` 초과, 재생 불가·연령 제한, 이미 대기 중인 곡과 중복.
  3. 통과하면 `request.arrived`(`kind: "song"`, `track`, `body` = 한마디)를 엔진에 보낸다. **링크는 `body`에 넣지 않는다** — L0의 URL 룰에 걸린다.
  4. 백엔드가 그 곡을 틀 차례가 되면 `track.queued`(`source: "request"`, `request_id`)로 보낸다. 엔진은 곡 소개에서 신청자와 한마디를 언급한다 (반영 ③단계).
  - **프론트 (구현됨)**: 신청곡 모달(`SongRequestModal.tsx`)은 링크 입력 또는 검색 결과 고르기 화면에서 한마디·익명 여부와 함께 `POST /api/stations/{id}/tracks`로 보낸다. 링크를 `prompt` 문자열로 보내지 않는다.
- **DJ 선곡 (제안 2026-11-15, #295)** — 사람이 플레이리스트를 채우지 않으면 곡이 없어 곡 소개 코너가 빠지고 DJ 멘트만 이어진다. 방 생성에서 고른 장르(`music_taste`)도 음악에 쓰이지 않았다. 곡마다 장르를 붙이는 방법이 미결이라(9.3절 3번), 곡 후보는 **엔진이 LLM으로 내고 백엔드가 YouTube에서 찾는다.** 곡을 찾아 틀고 대기열을 관리하는 것은 그대로 백엔드다.

  | type | 방향 | payload | 의미 |
  |---|---|---|---|
  | `track.suggest` | E→B | `{"suggest_id", "candidates": [{"title", "artist"}, …]}` | DJ가 낸 곡 후보 1~3개 `[예시]`, 앞의 것이 먼저다. `title`·`artist`는 LLM이 낸 문자열이라 없는 곡일 수 있다 — 검색어로만 쓴다 |
  | `track.queued` | B→E | 기존 payload에 `"source": "dj"`, `"suggest_id"`, `"candidate"`(채택한 후보의 순번, 0부터) | 찾은 곡이 다음 곡이 될 때 지금과 같은 방식으로 보낸다 |
  | `track.suggest_failed` | B→E | `{"suggest_id", "reason"}` — `not_found` · `unavailable` · `busy` · `not_needed` | 넣지 못했다. 엔진은 다른 후보로 다시 제안한다 |

  - 백엔드는 후보를 차례로 `"{artist} {title}"`로 검색해, 신청곡과 같은 기준(길이 상한, 재생 가능, YouTube 영상)을 통과하는 검색 결과(최대 3개) 가운데 **제목에 라이브·커버 표시가 없는 첫 결과**를 대기열에 넣는다 (#305). 거르는 표시는 `live`·`cover`·`fancam`·`concert`·`karaoke`·`MR`·`inst`·`reaction`·`playlist`·`medley`·`1 hour`와 라이브·커버·직캠·콘서트·노래방·리액션·1시간·모음·메들리다. 영문은 낱말 단위로 보고, 후보의 제목·아티스트에 그 말이 있으면 거르지 않는다. 남는 결과가 없거나, 이번 방송에서 이미 튼 곡 또는 대기 중인 곡이면 다음 후보로 간다.
  - 검색과 음원 받기에는 길게는 몇 분이 걸린다. 백엔드는 제안 하나에 **최대 240초**를 쓰고, 그 안에 넣지 못하면 `track.suggest_failed`로 답한다. 음원 받기는 서버 전체에서 한 번에 하나라, 신청곡을 받는 중이면 60초까지 기다렸다가 `busy`로 답한다.
  - 엔진은 **`track.queued`의 `track`으로** 곡을 소개한다. 검색 결과가 제안과 달라도 소개와 실제 곡이 어긋나지 않는다. 제안에서는 고른 까닭 한 줄을 가져온다(`candidate`로 찾는다).
  - **찾은 곡이 제안한 곡으로 확인되면 제목과 가수는 제안한 것으로 소개한다 (#385, 2026-11-25)** — 가사 영상을 올리는 채널의 곡은 제목이 `가수 - 곡`, 가수가 채널 이름으로 와서("김광석 - 바람이 불어오는 곳" / "웅키") DJ가 "웅키의 …"라고 소개했다. 제안한 제목과 가수가 `track`의 제목·가수 어딘가에 **모두** 들어 있을 때만 확인된 것으로 본다(띄어쓰기·기호·대소문자는 보지 않고, 두 글자 이하의 이름은 낱말째 같아야 한다). 제목에 커버·라이브·리믹스 같은 말이 있으면 바꾸지 않는다. 하나라도 어긋나면 받은 `track` 그대로 소개한다. 엔진 안에서 DJ의 말만 바뀌고, 화면의 곡 정보와 `track_ref`는 백엔드 것 그대로다. 청취자가 신청한 곡(`source: "request"`)은 엔진이 가수를 모르므로 받은 이름을 쓴다.
  - **가수 자리의 이름이 영상을 올린 채널의 것으로 보이면 가수로 넘기지 않는다 (#385)** — 제목이 `A - B`로 나뉘는데 `artist`가 어느 쪽에도 없는 경우다(백엔드가 확신하지 못해 나누지 않은 곡). 프롬프트에 `곡: 제목 — 가수` 대신 `곡: 제목` / `영상을 올린 채널(가수가 아닐 수 있다): 이름`으로 넘긴다. 그대로 넘겼을 때 익명 신청곡 열 번 중 다섯 번을 "익명으로 신청해 주신 웅키님의 곡"이라고 소개했고, 신청곡이 아닐 때도 열 번 모두 채널 이름을 말했다. 고친 뒤에는 0번이다. 이름을 지우지 않는 것은 가수의 채널일 수도 있어서다(`밤편지 - Through the Night` / `아이유` — 이 경우 DJ는 "아이유의 밤편지"로 소개한다).
  - **익명 신청곡** — 백엔드는 이름을 밝히지 않은 신청자의 `nickname`을 `익명`으로 보낸다. 엔진은 이것을 닉네임으로 넘기지 않고 "익명으로 들어온 신청곡임을 알린다 — 신청자를 이름으로 부르지 않는다"고 지시한다.
  - **언제 제안하나** — 엔진은 들고 있는 다음 곡이 없을 때만 제안한다. 백엔드가 다음 곡을 알려 주는 시점(방송 시작, `track.started` 직후)에서 5초 `[예시]`를 기다려도 `track.queued`가 없으면 보낸다. 소개한 곡이 아직 시작되지 않았으면 그 `track.started`를 기다린다(상한 60초 `[예시]`).
  - **우선순위** — 신청곡이 먼저다. 신청곡끼리는 신청한 순서대로 튼다 — 신청곡이 밀어내는 다음 곡은 플레이리스트 곡과 DJ 선곡뿐이고, 먼저 온 신청곡(투표 결과 곡 포함)은 밀어내지 않는다 (#390). DJ 선곡은 끼어들지 않는다 — 다음 곡이 비어 있을 때만 다음 곡이 되고, 신청곡처럼 정해 둔 다음 곡을 밀어내지 않는다. 플레이리스트가 있으면 엔진이 다음 곡을 늘 들고 있어 제안하지 않는다. 다음 곡이 이미 정해져 있는데 제안이 오면 백엔드는 찾지 않고 `not_needed`로 답한다. DJ 선곡은 플레이리스트에 넣지 않으므로 되풀이 재생되지 않는다. 아직 소개하지 않은 DJ 선곡과 같은 곡을 청취자가 신청하면 신청곡만 남긴다.
  - **한 번에 하나** — 답이 오기 전에는 다시 제안하지 않는다. 300초 동안 답이 없으면 다시 제안한다(백엔드의 240초보다 길어야 같은 자리에 두 번 제안하지 않는다). 연달아 3번 `[예시]` 실패하면 2분 `[예시]` 쉰다.
  - **구현 상태** — 엔진(`inputs/song_picks.py`)과 백엔드(`apps/backend/app/dj_picks.py`) 모두 구현했다. 엔진은 설정 `pipeline.emit_song_picks`(기본 꺼짐)로 켠다 — 백엔드가 배포된 뒤에 켠다(그 전의 백엔드는 `track.suggest`를 격리한다). **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다 (#295).** 엔진은 가짜 백엔드(시나리오 실행기)로, 백엔드는 검색과 음원 받기를 바꿔 끼운 테스트로 확인했다. **실제 YouTube 검색과 음원 받기로는 아직 돌려 보지 못했다.**
- **선곡 투표** — 마지막 곡은 투표로 정한다. 투표 진행은 프론트·백엔드 기능이고, 엔진은 투표 안내 멘트만 만든다. 결과 곡은 `track.queued`(`source: "vote"`)로 받는다.

### 3.5 게시판 사연 (결정 2026-10-08)

청취자가 **전체 게시판**에 올린 사연 중, 그 방송의 주제에 맞는 것을 골라 사연 코너에서 읽는다. 백엔드 구현은 #169(PR #196), 다중 방송에서의 회수는 #161(PR #236)이다. 채팅 요청(`request.arrived`)과 달리 **실시간 반응 대상이 아니다** — 접수 확인(ack)을 보내지 않고, `L_ack`·`L_res` 측정 대상도 아니다.

| type | payload | 엔진 동작 |
|---|---|---|
| `board.story` (`:in`) | `{"story_id", "body", "author_ref", "nickname", "posted_at", "tags"}` | L0 검사 → 통과하면 그 방의 사연 풀에 적재 |
| `board.story.withdrawn` (`:in`) | `{"story_id"}` | 다른 방에서 읽혔거나 작성자가 지운 사연 — 풀에서 뺀다 |

- `story_id`는 `story_{게시글 ID}`다. 백엔드는 이 접두사로 사연 멘트를 요청과 구분하고(신청곡의 `music_`과 같은 방식), 사연에는 요청 상태를 기록하지 않는다. 엔진도 사연에는 `request.state`를 보내지 않는다.
- `nickname`은 게시글 작성자 이름으로, 방송에서 부를 이름이다. 엔진이 L0 검사를 하고 통과하지 못하면 익명으로 읽는다. `author_ref`(내부 ID)는 프롬프트에 넣지 않는다.
- `tags`는 지금 항상 빈 배열이다. 게시글에 태그가 없다.

**역할 나눔** — 백엔드가 **후보를 보내고**, 엔진이 **주제에 맞는지 판정해 무엇을 언제 읽을지** 고른다.

1. 엔진이 `station.started`로 확정된 주제(`topic`)를 알린다. 호스트가 주제를 비웠으면 엔진이 생성한 값이다 — 그래서 후보 추리기는 `station.started` 이후에 시작한다.
2. 백엔드가 전체 게시판에서 아직 안 읽힌 사연을 최신순으로 **최대 30개** `[예시]` 골라 `board.story`로 보낸다. 방송 중 새 사연이 올라오면 그때 보낸다. **주제로는 거르지 않는다** (2026-11-07 회의 — 게시글에 태그가 없어 주제 판정은 엔진이 맡는다).
   - 대상 방송: 사연토크(`talk`) 형식이고 `story_corner`가 있는 방송만.
   - 대상 글: 최근 7일 `[예시]` 안에 쓴 500자 `[예시]` 이하의 글. 엔진에는 사연 길이 처리가 없어 긴 글은 백엔드가 뺀다. 이 기능을 처음 켠 시각보다 먼저 쓴 글도 뺀다(작성 화면 안내를 보지 못한 글이다).
   - 재시도해도 같은 사연을 한 방송에 두 번 보내지 않는다.
3. 엔진은 받은 사연을 모아 LLM으로 주제 관련도를 한 번 판정하고, 관련 없는 사연은 풀에서 뺀다(LLM이 실패하면 키워드 일치로 대신, #204). 남은 풀에서는 **규칙으로** 고른다 — 아직 안 읽은 것, 최근 것, 태그·주제 일치. 게시판 사연은 `story_corner`의 주 소재(FEATURE)다 ([CORNER_DESIGN.md](CORNER_DESIGN.md) 5.4절, 7.5절).
4. 읽은 사연은 그 멘트의 `segment.submitted.request_ref`에 `story_id`가 실려 나간다.

**한 번 읽힌 사연은 다른 방 후보에서 뺀다** (결정 2026-10-08)

- 백엔드는 `story_id`가 실린 멘트의 `PUBLISHED`를 받으면 그 사연을 "읽힘"으로 표시하고, 그 사연을 후보로 보낸 **다른 방들**에 `board.story.withdrawn`을 보낸다. 읽힌 사연은 다음 방송 후보에서도 빠진다.
- 방송 중에 작성자가 글을 지우면 후보로 보낸 모든 방에 `board.story.withdrawn`을 보낸다. 이미 제출된 세그먼트는 그대로 나간다.
- 두 방이 거의 동시에 같은 사연을 고르는 경우는 막지 못한다 — 먼저 `PUBLISHED`된 쪽이 이긴다. 막으려면 백엔드에 "읽기 예약" 단계가 필요한데, MVP에서는 받아들인다.
- 사연이 읽히면 백엔드가 작성자에게 "OO 방송에서 읽혔어요"를 알린다 (F-15와 같은 결).
- 전체 게시판이므로 **어떤 방송에서든 읽힐 수 있다는 점을 작성 화면에 알린다.** 개인정보 검사(L0)는 엔진이 받을 때 한다 — 백엔드에는 안전 규칙이 없어 게시 시점 검사는 하지 않는다. 엔진에서 걸러진 글은 읽히지 않을 뿐 작성자에게 따로 알리지 않는다.
- 사연 본문은 외부 텍스트다 — 프롬프트에는 데이터 블록으로만 들어간다.

### 3.6 BGM과 더킹 (결정 2026-10-08)

**MVP는 "멘트 밑에 별도 BGM을 깔고, DJ가 말할 때만 BGM을 줄이는" 방식만 구현한다.** 곡과 멘트는 지금처럼 번갈아 나가고 겹치지 않는다. 실제 곡 위에 겹쳐 말하는 방식(talk-over)은 MVP 이후로 미룬다 (아래).

```
시간 →
곡      [■■■■■ 곡 A ■■■■■]                                  [■■■■ 곡 B ■■■■]
멘트                       [멘트 1]  [멘트 2]   [멘트 3]
BGM                       [▁▁▁▁▁▁▁▁▃▃▁▁▁▁▁▁▁▁▃▃▁▁▁▁▁▁▁]
                          ↑ 곡이 끝나면 페이드인     ↑ 다음 곡 전에 페이드아웃
                          ▁ 멘트 중 (작게)  ▃ 멘트 사이 (조금 크게)
```

**백엔드가 할 일** (믹싱은 백엔드 담당)

- **BGM이 나가는 구간** — 곡이 끝난 뒤부터 다음 곡이 시작되기 전까지(멘트가 이어지는 구간). 곡이 재생되는 동안에는 BGM을 끈다.
- **더킹** — 멘트가 나가는 동안 BGM을 −15dB `[예시]`로 줄이고, 멘트 사이 빈 구간에서는 조금 올린다. 오르내릴 때 0.3초 `[예시]` 페이드.
  - 엔진이 멘트의 길이(`duration_ms`)와 순서를 정확히 알려주므로, 소리를 감지하는 방식(sidechain)은 필요 없다 — 멘트 구간을 알고 볼륨만 조절하면 된다.
- **BGM 음원** — 저작권 문제가 없는 로열티 프리 연주곡 몇 개를 반복 재생한다. 방 분위기에 맞춰 고를지(예: persona `music_taste`, `style.energy`)는 선택 사항이다.

**엔진이 할 일** — 없다. 기존 `segment.submitted`의 `kind`(`speech`·`ack`·`filler` = 멘트, 곡은 `music_ref`)로 백엔드가 멘트 구간을 구분할 수 있다.

#### MVP 이후: 곡 위에 겹쳐 말하기 (talk-over) — 보류

DJ가 실제 곡의 끝부분·인트로 위에 겹쳐 말하고 그동안 곡 볼륨을 줄이는 연출이다. 실제 라디오에 가깝지만, 백엔드가 곡과 멘트를 정확한 시점에 동시에 섞어야 해서 믹싱 구조 변경이 크다. 보컬 시작 시점을 모르면 인트로 위 멘트가 가수 목소리와 겹치는 문제도 있다. 다시 다룰 때의 출발점:

- 순서 — 곡 **끝부분**에 겹치기(쉬움) → 곡 **인트로**에 겹치기(보컬 시작점 문제).
- 엔진은 `segment.submitted`에 `"overlay": {"track_ref", "anchor": "start"|"end", "lead_ms"}`를 붙이고, 멘트가 겹칠 구간보다 길면 백엔드는 겹치지 않고 차례로 튼다.

## 4. 전달 보장

- **at-least-once.** 엔진은 이벤트 처리가 끝난 뒤 `XACK`한다. 엔진이 처리 도중 죽으면 재기동 시 자기 consumer의 pending(ID `0`)부터 다시 처리한다. 백엔드는 `event_id`로 중복을 무시할 수 있어야 한다.
- 엔진 consumer 이름은 `engine-{hostname}`이다. 재기동해도 같은 이름이어야 pending을 되찾는다.
- 계약 위반 메시지(필드 누락, JSON 오류)는 엔진이 `TRANSPORT_BAD_EVENT` 로그를 남기고 ACK한다. 붙잡고 있으면 뒤 메시지가 전부 막히기 때문이다.
- 엔진 발행이 실패하면(Redis 다운) `TRANSPORT_FAILED` 로그만 남기고 방송을 계속한다. 재제출 큐는 M2.
- 엔진의 이벤트 수신 루프는 연결이 끊기면 3초 뒤 다시 구독한다.
- `engine.health`는 **최신값만 의미 있는 이벤트**다. 백엔드는 밀린 하트비트를 따라잡을 필요 없이 마지막 것만 반영하고 ACK하면 된다.

백엔드 소비 측 권장 사항:

- `XREADGROUP GROUP backend <consumer>` → 검증 → 방송 큐 적재 → `XACK` 순서. 적재 전에 ACK하지 않는다.
- 세그먼트 중복 방지는 `payload.id` 기준 (예: `SET seen:{id} 1 NX EX 86400`).
- 죽은 consumer의 pending은 `XAUTOCLAIM`(min-idle 예: 30초)으로 회수한다.
- **방송별 소비자는 하나**여야 한다. HTTP worker마다 consumer를 띄우면 세그먼트가 여러 FFmpeg 파이프라인으로 흩어진다.
- Redis 재기동 시 스트림이 유실되지 않도록 AOF(`appendonly yes`, `appendfsync everysec`)를 켠다.

**Redis 인증 (결정 2026-10-08)** — 단일 VM 배포 전제로, Redis는 `127.0.0.1`에만 바인딩하고 `requirepass`로 비밀번호를 건다. 엔진·백엔드 모두 `ONAIR_REDIS_URL`(`redis://:비밀번호@127.0.0.1:6379/0`) 환경변수로 받는다. MVP에서는 ACL 사용자를 나누지 않는다.

## 5. 오디오 파일

- **공유 오디오 루트**: 엔진 `transport.audio_dir`과 백엔드 설정이 같은 디렉토리를 가리킨다. 단일 머신 배포 전제다.
- **audio_ref**: 루트 기준 POSIX 상대 경로 — `{station_id}/seg_xxx.mp3`, `{station_id}/ack/ack_N.mp3`. 백엔드는 루트 밖으로 벗어나는 경로(`..`, 절대 경로)를 거부하고 파일 존재를 확인한다.
- **곡 음원**: 공유 폴더에 두지 않는다. 백엔드가 YouTube에서 직접 재생한다 (3.4절). 엔진은 곡 오디오에 접근하지 않는다.
- **원자적 쓰기**: 엔진은 같은 디렉토리에 `.{이름}.{랜덤}.tmp{확장자}`로 쓴 뒤 `os.replace`로 교체하고, 교체가 끝난 뒤에만 메시지를 발행한다. 메시지를 받았다면 파일은 완성본이다. 백엔드는 `.`으로 시작하는 파일을 무시한다.
- **포맷**: 제공자 원본 그대로 쓴다(cartesia·google·edge는 mp3, gemini·dummy는 wav). 확장자로 구분한다. 샘플레이트와 음량(loudnorm)은 백엔드 FFmpeg가 HLS로 변환할 때 정규화한다.
- **duration_ms**: 엔진이 파일에서 실측한다(mutagen).
- **읽기 전용**: 오디오 파일은 엔진 TTS 캐시와 하드링크로 내용을 공유할 수 있으므로 제자리에서 수정하지 않는다. 삭제는 괜찮다.
- **TTS 캐시**: 엔진 전용이며 공유 루트 밖(`var/tts_cache`)에 있다. 백엔드와 무관하다.

### 5.1 정리 정책 (결정 2026-10-08 — 미구현)

| 대상 | 삭제 주체 | 시점 |
|---|---|---|
| `{station_id}/seg_*` (제출된 세그먼트) | 백엔드 | `PLAYED` 후 24시간 |
| `{station_id}/ack/*` | 백엔드 | 여러 번 재사용되므로 `PLAYED`로 지우지 않는다. 방송 종료 후 24시간이 지나면 디렉토리째 삭제 |
| 제출되지 않은 파일 (생성 취소 등) | 엔진 | 기동 시·주기적으로, 발행 기록에 없고 1시간 이상 된 파일 |
| `.`으로 시작하는 임시 파일 | 엔진 | 비정상 종료 잔여물 — 1시간 이상 된 것 |
| TTS 캐시 | 엔진 | 용량 상한 초과 시 오래 안 쓴 것부터 (LRU) |

## 6. 엔진이 여는 REST — 구현 (#64)

**결정 (2026-10-08)**

- 포트 **8100** `[예시]`, `127.0.0.1`에만 바인딩한다 (단일 VM — 백엔드만 접근).
- 인증: `Authorization: Bearer {ONAIR_ENGINE_TOKEN}`. `/health`만 인증 없이 연다.
- 버전 접두사 `/v1` (`/health` 제외).

### 6.1 조회 (GET)

상태를 바꾸는 호출은 전부 Redis 이벤트로 가고, 스테이션 현재 상태는 하트비트로 간다. 여기 남은 것은 **양이 많아 스트림에 실으면 안 되는 것**(결정 로그)과 전역 집계다. 곡 카탈로그 조회 2개는 YouTube 전환으로 없앴다.

| endpoint | 용도 | 남기는 이유 | 엔진 현황 |
|---|---|---|---|
| `GET /health` | 프로세스 생존 | 하트비트가 끊긴 것이 "엔진 다운"인지 "Redis 문제"인지 가름 | 구현 — `{"ok": true, "stations": n}` |
| `GET /v1/engine/status` | 전역 상태 — 기동 스테이션 수, 동시 생성 여유, 지연 P95 | 하트비트는 스테이션 단위라 전역 합계가 없음 | 구현 — 스테이션별 진행 중 생성·대기 요청 수, 최근 10분 생성 지연(LLM+L2+TTS) P95. **전역** 동시 생성 상한은 아직 없어 방당 상한(`max_concurrent_per_station`)을 보낸다 |
| `GET /v1/voices?native_only=true` | 방 생성 폼의 보이스 선택지 — `{"provider", "voices": [{"id", "name", "gender", "description", "native"}]}`. 기본은 한국어 원어민 보이스만, `false`면 한국어를 말하는 다국어 보이스도 | 보이스 목록은 TTS 제공자에 달려 있고 엔진만 키를 가진다 | 구현 (#64) — 10분 캐시, 더미 TTS면 개발용 보이스 2개 |
| `GET /v1/stations/{stationId}/decisions` | 결정 로그 (생략 결정 포함) | 초당 1.5건 규모라 스트림에 실을 수 없음. 정책 비교 실험의 핵심 데이터 | 구현 — `?after={id}&limit={1~500}` → `{"decisions": [{"id", "at", "context", "decision"}], "next"}`. `next`가 `null`이면 끝. 끝난 방송도 조회된다 |
| `GET /v1/stations/{stationId}/events` | 엔진 패널(데모 테스트 화면)용 이벤트 — 방송 시작, 코너 진입·종료·건너뜀·대체, 코너 변경 요청과 버린 멘트(#259), 입력 라우팅, 채팅 선별, 생성 단계별 시간, 사연 판정, 화제 전환, 집계 언급, 다음 곡, 기사 수집, 송출 | 엔진 안에서만 보이는 판단 과정이라 백엔드가 알 수 없음. 결정 로그와 같은 이유로 스트림에 싣지 않는다 | 구현 (#208) — `?after={id}&limit={1~500}` → `{"events": [{"id", "at", "kind", "summary", "data"}], "next"}`. `summary`는 화면에 그대로 쓸 한국어 문장, `data`는 구조화 값. 폴링은 마지막 `id`를 `after`로 넘긴다. 청취자 내부 ID(`requester_ref`)는 싣지 않고, 입력 본문은 40자까지 싣는다 |

### 6.2 persona 초안 생성 (POST — 결정 2026-10-08로 추가)

방 생성 화면에서 호스트가 폼을 채우면, 백엔드가 엔진에 persona 초안을 요청한다. 호스트가 화면에서 결과를 기다리는 **동기 요청·응답**이라, 상관 ID와 타임아웃을 따로 관리해야 하는 Redis 대신 REST로 둔다. 방송 흐름(제출·요청·상태)은 그대로 Redis다. 생성 방식은 [persona.md](persona.md) 3절.

| endpoint | 요청 | 응답 |
|---|---|---|
| `POST /v1/personas/drafts` | `{"form": {폼 입력}, "count": 3}` | `200 {"drafts": [persona, ...]}` — 각 초안은 3.3절 `persona` 형식(`persona_id` 제외). `422` 폼 검증 실패, `503` LLM 사용 불가 |
| `POST /v1/personas/check` | `{"persona": {...}}` — 호스트가 고친 최종본 | `200 {"ok": true}` 또는 `422 {"errors": [{"field", "reason"}]}` — 스키마 검증 + 호스트가 고친 텍스트의 L0 검사 + 보이스가 TTS 제공자 목록에 있는지 |

폼 입력(`form`):

```json
{
  "formality": "polite",
  "energy": "low",
  "humor": "rare",
  "music_taste": ["발라드", "어쿠스틱"],
  "voice": "<보이스 ID>",
  "dj_name": null,
  "host_note": "공부하는 사람 옆에 조용히 있어 주는 DJ"
}
```

- 폼은 공용 스키마 [packages/onair_schema](../packages/onair_schema/) `PersonaForm`으로 검증한다 — 백엔드도 같은 모델을 쓸 수 있다. `count`는 1~5 (기본 3).
- 폼 검증 실패는 FastAPI 기본 `422 {"detail": [...]}`, `host_note`의 L0 위반과 모르는 보이스는 `422 {"errors": [{"field": "form.host_note"|"form.voice", "reason"}]}`다. LLM 키 누락·장애·시간 초과·쓸 만한 초안 없음은 `503 {"detail"}`.
- `dj_name`은 선택이다. 비우면 엔진이 초안마다 이름을 제안한다.
- `host_note`는 선택 자유 문장(최대 100자 `[예시]`)이다. 엔진은 L0 검사 후 데이터 블록으로만 프롬프트에 넣는다.
- 응답 시간 목표 15초 이내 `[예시]`. 초과하면 백엔드는 타임아웃 후 재시도 버튼을 보여준다.
- 첫 노래·방송 시간·주제는 persona가 아니라 방 정보라 이 요청에 넣지 않는다 (`station.created`에 직접 들어간다).

### 6.3 REST로 두지 않고 푸시로 처리하는 것

| 노션 표 항목 | 대신 어떻게 | 비고 |
|---|---|---|
| 스테이션 목록·상태 조회 | `station.created`/`station.closed`로 목록을 알고, 상태는 `engine.health` | 백엔드가 자기가 만든 스테이션을 이미 알고 있다 |
| 요청 큐 조회, 요청 상태 조회 | `request.state` 전이를 쌓아 백엔드가 재구성. 대기 건수는 하트비트 `pending_requests` | 상태 머신의 원천은 어차피 엔진 통보다 |
| 러닝오더 조회 | 현재 위치는 하트비트 `order_position`·`next_slot` | 백엔드가 재구성하기 번거로우면 그때 REST로 되돌린다 (결정 2026-10-08) |
| 편성 정책 조회 | 파라미터는 `station.created`, 적용된 이름은 하트비트 `policy_name` | |
| 세그먼트 메타 재조회 | 백엔드가 `segment.submitted`를 자기 큐에 보관 | 엔진은 제출 후 메타를 보관하지 않는다 |

### 6.4 신청곡 판정 (POST — 결정 2026-11-15, #301)

청취자가 신청한 곡이 방의 장르와 분위기에 어울리는지 엔진이 판정한다. 방 생성에서 고른 장르(`music_taste`)가 DJ 선곡에는 쓰이지만(3.4절) 신청곡에는 쓰이지 않았다. 청취자가 화면에서 결과를 기다리는 동기 요청이라 REST로 둔다. 백엔드는 **음원을 받기 전에** 묻는다 — 어울리지 않는 곡은 신청하는 순간에 알리고 대기열에 넣지 않는다.

```
POST /v1/stations/{station_id}/song-requests/check
{"title": "영상 제목", "artist": "채널 이름"}

200 {"fit": true,  "judged": true,  "reason": null}
200 {"fit": false, "judged": true,  "reason": "강렬한 스래시 메탈 곡으로, 발라드·인디 선곡 분위기와 어울리지 않습니다."}
200 {"fit": true,  "judged": false, "reason": null}
404  그 방송이 엔진에 떠 있지 않다
```

| 필드 | 설명 |
|---|---|
| `title` | 1~200자, 필수. YouTube 영상 제목 그대로 — "Official MV", "가사" 같은 말은 엔진이 무시한다 |
| `artist` | 0~200자. 채널 이름이어도 된다 |
| `fit` | 이 방에 틀어도 되는가. **확실히 어울리지 않을 때만 `false`다** |
| `judged` | 판정을 실제로 했는가. `false`면 판정하지 못해 통과시킨 것이다(4초 `[예시]` 안에 답을 못 냄, LLM 장애, 해석 실패). 이때 `fit`은 항상 `true`다 |
| `reason` | 거절한 까닭 한 문장. 엔진 패널과 기록용이다 — LLM이 쓴 문장이라 청취자 화면에는 고정 문구를 쓴다 |

- **통과가 기본이다.** 맞는 곡을 거절당하는 쪽이 청취자에게 더 나쁜 경험이다. 엔진은 모르는 곡과 판단이 서지 않는 곡을 통과시키고, 백엔드는 엔진이 답하지 않거나(시간 초과, 연결 실패, 404, 5xx) `judged`가 `false`면 통과시킨다.
- 기준은 persona의 선곡 취향(장르)과 스테이션 컨셉이다. 오늘의 화제와 어울리는지는 보지 않는다. 가사나 내용이 방송에 부적절한지도 보지 않는다(장르·분위기만 본다).
- 같은 곡을 다시 물으면 같은 답을 준다(방송 안에서). 방송 중에 DJ가 바뀌면(3.2절 `station.persona_changed`) 새 DJ의 선곡 취향으로 판정한다.
- 플레이리스트 등록(`source: "playlist"`)은 묻지 않는다 — 호스트가 넣는 곡이다.
- **구현 상태** — 엔진은 구현했다(`inputs/song_fit.py`). 백엔드도 구현했다(`app/song_fit.py`, #301): 신청곡 등록(`POST /api/stations/{id}/tracks`, `source: "request"`)에서 음원을 받기 전에 YouTube oEmbed로 영상 제목·채널 이름을 얻어 이 주소를 부른다. `judged: true`이고 `fit: false`일 때만 422 `{"detail": {"code": "song_not_fit"}}`로 거절하고 대기열에 넣지 않는다. 제목을 못 얻었거나 엔진이 5초 안에 답하지 않으면(전체 상한 9초) 통과시킨다. 엔진의 `reason`은 응답에 싣지 않는다. 프론트는 `detail.code`로 가려 고정 문구를 띄운다(#317).

## 7. 노션 "백엔드→엔진" 표 매핑

| 노션 항목 | 결정 |
|---|---|
| 프로세스 헬스 체크 | REST `GET /health` |
| 엔진 전역 상태 조회 | REST `GET /v1/engine/status` |
| 스테이션 기동 | Redis `station.created` (`engine:control`) → `station.started`/`station.rejected` |
| 스테이션 목록·상태 조회 | **REST 없음** — `station.created`/`closed` + `engine.health` |
| 스테이션 종료 | Redis `station.closed` (`reason`) |
| 요청 전달 | Redis `request.arrived` |
| 요청 큐·상태 조회 | **REST 없음** — `request.state` 전이 + 하트비트 `pending_requests` |
| 요청 취소 | Redis `request.cancelled` — 엔진 구현, 백엔드는 아직 보내지 않는다 |
| 백프레셔 통보 | Redis `backpressure` |
| 세그먼트 상태 전이 통보 | Redis `state.transition` |
| 상태 전이 일괄 통보 | **불필요** — 스트림에 연달아 XADD |
| 다음 세그먼트 가져오기 | **불필요** — 엔진이 `:out`으로 밀어준다 |
| 세그먼트 메타 재조회 | **REST 없음** — 백엔드가 `segment.submitted`를 보관 |
| 세그먼트 오디오 다운로드 | **불필요** — 공유 폴더 경로 |
| 곡 검색/목록, 곡 정보 조회 | **없앰** — 곡은 백엔드가 YouTube에서 고르고, 정보는 `track.queued`로 엔진에 준다 |
| 곡 오디오 다운로드 | **불필요** — 백엔드가 YouTube에서 직접 재생 |
| 러닝오더 조회 | **REST 없음** — 하트비트 `order_position` |
| 편성 정책 조회 | **REST 없음** — `station.created` + 하트비트 `policy_name` |
| 결정 로그 조회 | REST `GET /v1/stations/{stationId}/decisions` |
| (신규) persona 초안 생성 | REST `POST /v1/personas/drafts`, `POST /v1/personas/check` |

### 7.1 이름·표기 (결정 2026-10-08)

| 항목 | 노션 표 | 확정 |
|---|---|---|
| 요청 본문 | `text` | `body` |
| 요청자 식별 | `listener_ref` | `requester_ref` |
| 수신 시각 | payload `received_at` | envelope `at`을 쓰고 payload에는 넣지 않는다 |
| 요청 상태 표기 | `QUEUED`, `GENERATING` (대문자) | 전송은 소문자 고정, 콘솔 표시에서만 대문자 변환 |
| 백프레셔 단위 | `d_total_ms` | `_ms`로 통일 |
| 경로·필드 표기 | 경로 `{stationId}` camelCase | 경로는 camelCase, JSON 필드는 snake_case |

## 8. 로컬에서 확인하기

```powershell
# Redis (WSL)
wsl sudo apt install -y redis-server
wsl redis-server --daemonize yes

# 엔진 (apps/engine)
onair-engine --transport redis --tts dummy

# 엔진이 발행한 메시지 보기
wsl redis-cli XRANGE engine:st_local_dev:out - + COUNT 5

# 백엔드 대신 청취자 요청 넣기
wsl redis-cli XADD engine:st_local_dev:in '*' type request.arrived contract_version 1 event_id evt_demo1 station_id st_local_dev at 1789500000 payload '{"request_id":"req_demo1","kind":"story","body":"요즘 잠이 안 와요","requester_ref":"listener_1"}'
```

## 9. 결정 기록과 남은 미결 사항

### 9.1 2026-10-08 확정 (구 미결 사항 1~11)

| # | 항목 | 결정 |
|---|---|---|
| 1 | 시각 형식 | Unix 초(소수점 포함). envelope `at`과 페이로드 시각 필드 모두 (2장) |
| 2 | `station.created` 페이로드 | persona 본문을 싣는다. 필드는 3.3절 |
| 3 | 소비 그룹 | `:out`은 `backend` 그룹을 백엔드가, `:in`·`engine:control`은 `engine` 그룹을 엔진이 `MKSTREAM`으로 만든다 (1장) |
| 4 | Redis 인증 | `127.0.0.1` 바인딩 + `requirepass`, `ONAIR_REDIS_URL`로 주입 (4장) |
| 5 | `engine.health` | 5초 주기, 필드는 3.1.1. 필드 추가는 버전을 올리지 않는다 |
| 6 | 파일 보존 기간 | 24시간 (5.1절) |
| 7 | 이름·표기 | 7.1절 |
| 8 | REST 포트·인증·버전 | 8100 `[예시]`, `127.0.0.1`, Bearer 토큰, `/v1` (6장) |
| 9 | `request.cancelled` | 3.2절 — 생성 중이면 끝까지 만들고 버린다, 제출 후는 백엔드 몫, 상태 `cancelled` 추가 |
| 10 | 곡 음원 경로·라이선스 | YouTube 전환으로 해당 없음. 곡 정보는 `track.queued` (3.4절) |
| 11 | 푸시 대체 항목 | 그대로 둔다. 백엔드가 재구성하기 번거로운 항목이 생기면 그 항목만 REST로 되돌린다 |

### 9.2 2026-10-08 추가 결정

| 항목 | 결정 |
|---|---|
| 게시판 사연 범위 | 전체 게시판에서 방송 주제에 맞춰 백엔드가 후보를 추린다. 한 번 읽힌 사연은 다른 방 후보에서 뺀다 (3.5절) |
| 플레이리스트 선곡 | 백엔드가 persona `music_taste`를 최대한 반영한다 |
| 선곡 투표 안내 | 종료 15분 전 |
| 다음 곡 | 백엔드가 항상 하나 미리 정해 둔다 (3.4절) |
| 신청곡 | 전용 폼(곡 제목·아티스트·링크·한마디) + 검색 결과 중 고르기 (3.4절) |
| 더킹 | MVP는 멘트 밑 별도 BGM + 더킹만. 곡 위에 겹쳐 말하기는 MVP 이후 (3.6절) |

### 9.3 남은 미결 사항

1. BGM 음원 — 로열티 프리 연주곡 출처, 방 분위기별로 고를지 (3.6절)
2. 게시판 사연과 주제를 맞추는 방법 — 태그 / 임베딩 유사도 (3.5절)
3. 장르 라벨링 방법 — 플레이리스트 선곡과 `music_taste` 매칭에 필요. 비공식 YouTube API는 약관·차단 위험이 있어, 공식 음악 메타데이터 서비스(Last.fm·MusicBrainz 태그) → 없으면 LLM 분류를 권장
4. 예시값 확정 — REST 포트, persona 필드 길이 제한, 초안 응답 목표, 사연 후보 수, 신청곡 검색 결과 수·길이 상한
5. 위치 삽입 지원 여부 (10.9절)

## 10. 계약 v2 — 코너 재설계 반영

코너·입력 반영 재설계([CORNER_DESIGN.md](CORNER_DESIGN.md))에 따른 계약 변경이다. 2026-10-12에 제안했고 2026-11-15에 운영을 v2로 바꿨다(#157, 전환 순서는 10.10절). 이미 구현된 필드의 의미가 바뀌어(`request.arrived.kind`, `request.state` 값, `segment.submitted.request_ref`) 버전을 올렸다.

- **문서 초안과 구현을 나눈다** (PR #101 백엔드 리뷰, 2026-10-12) — 이 장은 방향에 대한 합의이고, 실제 v2 구현은 항목별로 해당 개발 단계에서 이슈로 확정한다. 아직 정하지 않은 세부는 `[확정 전]`으로 표시하고 10.11절에 모았다.
- 백엔드 검토 결과: 재생 시점 구분(10.6)과 v1 유지·v2 분리 방향에 동의. `kind`·`nickname`·`input_refs` 전환 가능. 위치 삽입(10.9)은 구현 가능하나 현재 미지원.

### 10.1 변경 요약

| 이벤트 | 방향 | 변경 |
|---|---|---|
| `station.created` | B→E | `format`, `corners`, `news_sections`, `intensity`, `experiment` 추가. `policy` 제거 (10.2) |
| `request.arrived` | B→E | `kind`를 `chat`\|`message`\|`song_request`로 변경(`story`·`mood` 폐지), `nickname` 추가 (10.3) |
| `request.state` | E→B | state 값을 입력 상태로 교체 (10.4) |
| `segment.submitted` | E→B | `request_ref` 단일 값 → `input_refs` 배열, 입력별 `reflection_levels` 추가, `kind: ack` 폐지 → `glue` (10.5) |
| `segment.started` | B→E | **신설** — 서버 방송 시간상 세그먼트 재생 시작. 입력의 `REFLECTED` 확정과 `L_reflect`·`quote_age` 계산. `state.transition`(`PUBLISHED`·`PLAYED`)은 의미 그대로 (10.6) |
| `corner.changed` | E→B | **신설** — 현재 코너와 입력 계약 요약. 활성화는 기준 세그먼트의 재생 시작 시점 (10.7) |
| `vote.open` / `vote.result` | E→B / B→E | **신설** — 투표 열기 / 집계 결과. 창은 기준 세그먼트의 재생 시작부터 (10.8) |
| `segment.insert_before` | E→B | **신설 `[실험 조건 후보]` `[확정 전]`** — 지연 결합용. M6 별도 작업 (10.9) |
| `board.story` | B→E | 변경 없음. `tags`에 양자택일형 고민 표시 추가 `[미정]` |
| `station.created` `persona` | B→E | TTS Gemini 전환 — `voice` 값이 Gemini 보이스 ID로 바뀌고 `voice_style`·`voice_description` 추가. voice design REST 신설 (10.12) |
| `engine.health` | E→B | `order_position`·`next_slot`·`policy_name` → `corner`·`step`·`experiment`, 풀·inbox 크기 추가 (필드 추가는 버전 무관, 3.1.1) |
| `request.cancelled` | B→E | 풀·inbox에 있으면 빼고 `cancelled`. 이미 `selected`면 제출 전 결과를 통째로 버리고 그 단계를 다시 만든다 (10.1.1) `[확정 전]` |

#### 10.1.1 `selected` 이후 취소 `[엔진 안 확정 2026-11-12 — 백엔드 확인 대기]`

제출 후에 백엔드가 세그먼트를 뺐을 때의 통보는 새 이벤트를 만들지 않고 `segment.discarded`(3.2절, #259)를 쓴다 — 엔진은 그 세그먼트가 인용한 입력을 되돌린다. 아래 표의 `state.transition` 통보안은 이것으로 대체한다.

합성된 음성에서 입력 하나만 지울 수는 없다. 그래서 취소된 입력이 들어간 세그먼트는 **세그먼트 단위로** 처리한다.

| 취소 시점 | 엔진 동작 |
|---|---|
| `selected`(생성 중, 제출 전) | 생성이 끝나면 그 결과를 **통째로 버린다**(제출하지 않음). 같은 세그먼트에 함께 들어간 다른 입력은 창이 남아 있으면 풀·inbox로 되돌리고, 그 단계는 취소된 입력을 뺀 채 **한 번 다시 만든다**. 다시 만들 시간이 없으면(버퍼 위험) 인용 없이 만들거나 filler로 대체한다. 취소된 입력은 `cancelled` |
| 제출 후(`segment.submitted` 이후) | 엔진은 아무것도 하지 않는다 (v1 3.2절과 같음). 그 세그먼트를 빼는 것은 백엔드 몫 — `MIXING` 전이면 큐에서 뺄 수 있다. 빼면 함께 들어간 다른 입력도 반영되지 않은 것이므로 백엔드가 `state.transition`으로 알려 주면 엔진이 풀로 되돌린다 `[확정 전: 통보 방식]` |

- 다시 만드는 비용(LLM·TTS 1회)은 취소가 드물다는 전제로 받아들인다. 실측에서 잦으면 "취소된 입력이 든 세그먼트는 그대로 버리고 다시 만들지 않는다"로 줄인다.

### 10.2 `station.created` 추가 필드

```json
{
  "broadcast_minutes": 60,
  "first_song": {"...": "..."},
  "topic": "시험 기간을 버티는 나만의 방법",
  "persona": {"...": "..."},
  "format": "talk",
  "corners": ["story_corner", "topic_talk"],
  "intensity": "mid",
  "experiment": null
}
```

| 필드 | 타입 | 필수 | 없을 때 | 제한 `[예시]` |
|---|---|---|---|---|
| `format` | `music`\|`talk`\|`news` | O | — | |
| `corners` | 문자열 배열 | `talk`만 | — | 2~3개, `story_corner`·`text_corner`·`topic_talk`·`dj_vs_listeners` 중 |
| `news_sections` | 문자열 배열 | `news`만 | — | 2~3개, 종합/경제/IT/스포츠/문화 중 |
| `intensity` | `low`\|`mid`\|`high` | | `mid` | `news`에서는 무시 |
| `experiment` | 객체 \| `null` | | `null` | 실험용 방만. `{"condition", "selector": "recency"\|"relevance"\|"diversity", "window_sec", "binding": "early"\|"late", "aggregate_ack"}` — [persona.md](persona.md) 2.3절 `ExperimentSpec` |
| ~~`policy`~~ | | | | 제거 — `SchedulingPolicy`가 없어진다 |

- 호스트 폼은 형식을 먼저 고르고, 형식에 따라 `corners` 또는 `news_sections`와 `intensity`를 보여준다([CORNER_DESIGN.md](CORNER_DESIGN.md) 8절). `experiment`는 호스트 폼에 노출하지 않는다.
- 검증 실패(형식과 맞지 않는 코너 등)는 v1과 같이 `station.rejected`(`invalid_payload`)다.

### 10.3 `request.arrived`

```json
{"request_id": "req_abc123", "kind": "chat", "body": "저는 새벽에 컵라면이요", "requester_ref": "listener_1", "nickname": "밤샘러"}
```

| `kind` | 보내는 곳 (프론트) | `body` 상한 `[예시]` |
|---|---|---|
| `chat` | 플레이어 채팅창 | 100자 |
| `message` | 플레이어 "사연 보내기" 폼 (v1의 `story`) | 1000자 (#401 — 200자를 넘으면 엔진이 첫 한두 문장만 그대로 읽고 나머지는 간추린다) |
| `song_request` | 신청곡 폼 (v1의 `song`) — `track` 필수, `body`는 한마디 | 60자 |

- `nickname`은 방송에서 부를 이름이다(`message`·`song_request` 낭독용). `requester_ref`(내부 ID)는 프롬프트에 넣지 않는다. 사연 보내기 폼에 "방송에서 닉네임이 불릴 수 있음" 동의 표시가 필요하다 `[미정]`.
- `mood`는 폐지한다(기획서 rev.11).
- 투표는 `request.arrived`로 보내지 않는다 — 백엔드가 집계해 `vote.result`로 한 번에 보낸다(10.8).

### 10.4 `request.state` 값

| state | 의미 | 종결 |
|---|---|---|
| `pooled` | 인용 후보 풀 | |
| `inboxed` | 그 입력을 쓰는 코너의 받은편지함 | |
| `collected` | 열린 질문 창에 수집됨 | |
| `held` | 반영하지 않는 구간(곡 재생 중 등) — 다음 코너에서 다시 라우팅 | |
| `not_on_air` | 이 형식은 방송에 반영하지 않음 (뉴스) | O |
| `selected` | 세그먼트에 들어감 (생성 중) | |
| `reflected` | 그 입력이 들어간 세그먼트가 재생되기 시작함 — payload에 `segment_id`, `started_at`(10.6) | O |
| `expired` | 창이 지나도록 선택되지 못함 / 방송 종료. v1에 먼저 추가해 양쪽에 구현됐다(#157) | O |
| `rejected` | 안전 검사 탈락 | O |
| `cancelled` | 취소됨 (v1과 같음) | O |

**v1 동안 엔진이 보내는 값** (#167) — 백엔드가 모르는 값은 이벤트째 격리되므로 바꿔 보낸다: `inboxed` → `queued`, `not_on_air` → `expired`, `cancelled`·`reflected`는 보내지 않고 계측에만 남긴다. 게시판 사연은 요청이 아니므로 상태를 보내지 않는다(3.5절).

**v2에서 엔진이 보내는 값** (#157, 2026-11-12 합의) — `pooled`, `inboxed`, `not_on_air`, `selected`, `reflected`, `expired`, `rejected`, `cancelled`.

- v1의 `screened`·`queued`·`generating`·`generated`는 보내지 않는다. 채팅은 안전 검사를 통과하면 바로 `pooled`, 문자와 신청곡 한마디는 `inboxed`가 첫 통보다.
- `reflected`는 엔진이 `segment.started`를 받은 뒤에 보낸다. payload는 `{"request_id", "state": "reflected", "segment_id", "started_at"}`이고 `started_at`은 받은 `segment.started`의 값 그대로다.
- `collected`는 투표(M5) 전까지, `held`는 엔진에 그 상태가 생길 때까지 보내지 않는다. 곡이 나가는 동안 온 채팅은 `pooled`로 기다린다.
- 요청 상태는 엔진이 보낸 값만 쓴다. 송출 상태(`mixing`·`published`·`played`)는 세그먼트 기록에만 남긴다. 종결 상태는 `reflected`·`expired`·`rejected`·`cancelled`·`not_on_air`이고 대기 집계는 나머지다. 신청곡은 엔진이 아니라 백엔드가 송출을 정하므로 지금처럼 송출 상태(`played`)로 끝낸다.

- `selected` 뒤 생성이 실패하거나 대본에 인용이 빠지면 `pooled`/`inboxed`로 되돌아갈 수 있다. 백엔드는 마지막 상태만 표시하면 된다.
- 프론트 표시 문구 예는 [CORNER_DESIGN.md](CORNER_DESIGN.md) 9.1절.

### 10.5 `segment.submitted`

```json
{
  "id": "seg_9be9401b85d7",
  "corner_type": "topic_talk",
  "kind": "speech",
  "input_refs": ["req_abc123", "req_abc130"],
  "reflection_levels": {"req_abc123": 2, "req_abc130": 3},
  "music_ref": null,
  "...": "나머지 필드는 v1과 같다"
}
```

- `input_refs`: 이 멘트가 반영한 입력의 `request_id` 또는 게시판 사연의 `story_id` 배열. 없으면 `[]`. v1의 `request_ref`를 대체한다 — 채팅 여러 건이 한 멘트에 인용될 수 있기 때문이다.
- `reflection_levels`: **입력별로** 이 멘트가 도달한 반영 단계(1~4, 기획서 4.2절). 같은 멘트라도 입력마다 다르다 — 예: 한 채팅은 인용·반응(②)만, 다른 채팅은 다음 화제가 됨(③, STEER). 키는 `input_refs`와 같고, 입력이 없으면 `{}` (PR #101 리뷰 반영 — 단일 `reflection_level` 대신).
- `kind`: `speech`\|`glue`\|`filler`. v1의 `ack`는 없어지고, 사전 렌더 접착 요소(코너 콜 등)는 `glue`다. 백엔드의 BGM 더킹 구분(3.6절)은 그대로 — 셋 다 멘트다.
- `text` (선택, #435): 이 멘트의 대본 원문 — 청취 화면 자막에 쓴다. 안전 검사를 통과한 최종 대본이고, TTS에 넣는 쉼 태그(`<short pause>`)는 넣기 전이다. 1~5,000자, 곡(`music`)에는 싣지 않는다. v1·v2 모두 받는다. 엔진은 합성한 멘트(`speech`·`filler`)와 글루(`glue`, 코너 콜 같은 고정 문구 — #457)마다 싣고, 비었거나 5,000자를 넘는 대본은 키를 빼고 보낸다 — 백엔드는 범위를 벗어난 `text`가 든 세그먼트를 통째로 버리기 때문이다. 백엔드가 자막을 다루는 방식은 [BACKEND_BROADCAST_RUNTIME.md](BACKEND_BROADCAST_RUNTIME.md) "자막".
- 사연 읽힘 처리(3.5절)는 `request_ref` 대신 `input_refs`에 `story_id`가 있는지로 판단한다.
- **`reflection_levels`의 값 (C2, 2026-11-12 확정)** — 입력별 정수 하나다. 그 멘트에서 그 입력이 도달한 가장 높은 단계를 싣는다: 인용·낭독은 `2`, 다음 화제가 되었거나(STEER) 한 단계의 주 소재(게시판 사연, 신청곡)면 `3`. 백엔드는 저장만 한다. 키는 항상 `input_refs`와 같다.
- **한 멘트에 입력 여러 건** (#267) — v2로 보낼 때 엔진은 한 멘트에 입력을 여러 건 실을 수 있다. 채팅은 참여 강도의 `quote_limit`까지(`high`는 2건, 오프닝은 1건), 주 소재가 있는 멘트(사연, 신청곡 소개)에는 주 소재와 채팅 1건을 함께 싣는다. `input_refs`의 순서는 주 소재, 그다음 채팅이다. 대본에 실제로 들어간 입력만 싣는다 — 인용 검사에서 빠진 입력은 `pooled`/`inboxed`로 되돌아가고 `input_refs`에 없다. `reflected`는 입력마다 따로 간다. v1로 보내는 동안은 지금처럼 한 건만 싣는다.

### 10.6 `segment.started` (B→E, 신설 — PR #99 백엔드 리뷰 반영)

엔진은 입력의 `REFLECTED`를 "그 입력이 들어간 세그먼트의 **재생이 시작된 시각**"에 확정한다(`PUBLISHED`가 아니라). `L_reflect`와 `quote_age`(재생 시작 시각 − 채팅 도착 시각)가 연구 지표이기 때문이다.

```json
{"segment_id": "seg_9be9401b85d7", "started_at": 1789497013.4}
```

| 이벤트 | 의미 | 엔진이 쓰는 곳 |
|---|---|---|
| `state.transition` `PUBLISHED` | HLS에 공개 | 방송 맥락 기록 기준 ([context-memory.md](context-memory.md) 3.1) |
| **`segment.started`** | 서버 방송 시간상 재생 시작 | 입력 `REFLECTED` 확정, `L_reflect`·`quote_age`·`topic_match` 계산 |
| `state.transition` `PLAYED` | 서버 방송 시간상 재생 완료 (기존 의미 유지 — [BACKEND_BROADCAST_RUNTIME.md](BACKEND_BROADCAST_RUNTIME.md)) | 계측(재생 완료 시각) |

- **`PLAYED`의 의미는 바꾸지 않는다.** 처음 제안은 `PLAYED`(완료) 시각에서 `duration_ms`를 빼 시작 시각을 추정하는 것이었지만, (1) 세그먼트가 끝나야 `REFLECTED`가 확정되어 요청자 UI의 "방송에 나왔어요"가 세그먼트 길이(15~45초)만큼 늦어지고, (2) 재생이 끊김 없이 이어졌다는 가정에 기대므로, 시작 시각을 백엔드가 직접 보내는 쪽으로 정했다.
- **측정 기준** — `started_at`은 청취자 기기의 실제 재생 시각이 아니라 **서버 방송 시간 기준**이다. 청취자 간 편차는 E_sync로 따로 잰다.
- **세그먼트 단위다** — 인용 구절이 아니라 그 구절이 들어 있는 **세그먼트의 시작 시각**이다. 인용이 세그먼트 중간에 있으면 `quote_age`가 실제보다 그만큼 작게 잡힌다. 이 한계를 실험 보고에 밝힌다.
- **보내는 범위 (결정 — PR #101 백엔드 리뷰)** — 백엔드는 엔진이 제출한 **모든 세그먼트**에 보낸다. 엔진은 `input_refs`가 빈 세그먼트의 통보는 상태 처리 없이 계측만 남긴다.
- **상태와 지표의 시각을 나눈다** — 엔진은 통보를 **받은 시점에** 입력을 `REFLECTED`로 바꾸고 `request.state`를 보낸다(UI 표시). 그러나 `L_reflect`·`quote_age`·`topic_match`는 받은 시각이 아니라 **페이로드의 `started_at`** 으로 계산한다 — 스트림 지연·재기동 후 몰아 받기가 지표에 섞이지 않게.
- **재전달·중복 (at-least-once, 4장)** — 엔진은 `segment_id` 단위로 멱등하게 처리한다. 같은 세그먼트의 통보가 다시 오면 처음 받은 `started_at`을 유지하고 상태 전이·계측을 다시 하지 않는다(ACK만). 입력이 이미 `REFLECTED`면 다른 세그먼트의 통보로 다시 전이하지 않는다 — 반영 횟수 집계는 입력당 첫 재생 한 번이다. 백엔드도 같은 세그먼트에 `started_at`을 바꿔 다시 보내지 않는다.

### 10.7 `corner.changed` (E→B, 신설)

```json
{"corner": "topic_talk", "title": "오늘의 이야기", "contract": {"chat": "quote", "message": "defer", "song_request": "defer"}, "segment_id": "seg_4b1f0c2a9e11"}
```

- **구현 상태** — 구현 (#170: 엔진 #167, 백엔드 PR #189, 프론트 PR #193). 엔진은 설정 `pipeline.emit_corner_changed`가 켜져 있을 때 보내고, 운영 설정(`config/station.example.yaml`)에서 켜 두었다. 대체 filler와 같은 코너 연속에는 보내지 않는다.
- **방송 시점에 맞춘다 (PR #101 백엔드 리뷰)** — 엔진은 코너를 실제 방송보다 앞서 편성하므로, 엔진이 코너에 들어간 시점에 화면을 바꾸면 청취자는 아직 앞 코너를 듣고 있다. 그래서 엔진은 `corner.changed`에 **그 코너의 첫 세그먼트 id**(`segment_id`, 보통 코너 콜)를 싣고, 그 세그먼트를 제출하기 **전에** 보낸다. 백엔드는 이 값을 들고 있다가 그 세그먼트의 **재생이 시작될 때**(10.6과 같은 시점) 프론트에 전달하고 현재 코너로 바꾼다. **기준 세그먼트가 송출되지 않으면**(폐기·교체) 그 코너는 활성화되지 않고 이전 코너 표시가 유지된다 (C3 확정 2026-11-12 — PR #189의 구현을 그대로 채택).
- 백엔드는 `/api/stations/{station_id}/stream/state`의 `currentCorner`(`corner`, `title`, `contract`)로 프론트에 전달한다. 프론트가 주기적으로 읽으므로 읽는 주기만큼 표시가 늦을 수 있고, 늦게 들어온 청취자도 같은 값(마지막으로 **활성화된** 코너)을 받는다(기획서 5.6절 늦은 합류). 방송 중이 아니면 `null`이다. 처음 안은 WebSocket 전달이었다.
- **`format` (선택, #260)** — 방송 중에 형식이 바뀌면(3.2절 `station.format_changed`) 백엔드의 방송 기록은 바로 바뀌지만 소리는 이미 만든 멘트가 나간 뒤에 바뀐다. 화면(코너 안내, 사연 보내기 버튼)을 소리에 맞추려면 형식도 이 이벤트로 알려야 한다. 엔진은 설정 `pipeline.emit_corner_format`이 켜져 있으면 `"format": "talk"\|"music"\|"news"`를 함께 싣는다. **기본값은 꺼짐이다** — 백엔드의 `CornerChanged`가 모르는 필드를 거절하므로(`extra='forbid'`), 백엔드가 이 필드를 받게 배포된 뒤에 켠다. 프론트는 `currentCorner.format`이 있으면 그것을, 없으면 `stationFormat`을 쓴다 백엔드는 이 필드를 받아 `currentCorner.format`으로 그대로 전달한다(2026-11-14, #157 1단계 PR). 엔진은 이 백엔드가 배포된 뒤에 켜면 된다. 프론트 표시는 `[프론트 답 대기]`. **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다 (#157).**
- 입력 라우팅은 엔진 기준 코너로 한다 — 화면 표시와 엔진 계약이 잠깐(버퍼 길이만큼) 어긋날 수 있다. 이 사이에 들어온 입력은 엔진이 다음 코너 계약으로 라우팅한다. 이 구간을 위한 안내 문구는 따로 두지 않는다 (C3 확정 2026-11-12).
- 프론트는 `contract`로 "지금은 채팅이 인용될 수 있는 시간", "사연은 문자 소개 시간에 읽혀요" 같은 안내를 띄운다. 값은 `quote`\|`steer`\|`read`\|`feature`\|`solicit`\|`closed`\|`defer`.

### 10.8 `vote.open` / `vote.result` (신설)

```json
// vote.open (E→B)
{"vote_id": "vote_01", "kind": "game", "question": "고백은 문자로? 전화로?", "options": ["문자", "전화"], "segment_id": "seg_7a0d3e5f1c22", "window_sec": 60}
// vote.result (B→E)
{"vote_id": "vote_01", "counts": {"문자": 12, "전화": 7}, "total": 19}
```

- `kind`: `game`(`dj_vs_listeners` 코너) \| `last_song`(엔딩 선곡 투표, F-36). `last_song`의 결과 곡은 v1처럼 `track.queued`(`source: "vote"`)로도 보낸다.
- **창은 방송 시점 기준이다 (PR #101 백엔드 리뷰)** — 엔진은 열 시각(`closes_at`)을 정할 수 없다. 대신 **기준 세그먼트**(`segment_id`, 선택지를 소개하는 멘트)와 창 길이(`window_sec`)를 보낸다. 백엔드는 그 세그먼트의 재생이 시작될 때 투표를 열고 `window_sec` 뒤에 닫아 `vote.result`를 보낸다. 엔진은 결과를 받은 뒤에 결과 공개 멘트를 만든다.
- **구현 상태 (#279)** — 엔진은 `kind: game`만 구현했고 설정 `pipeline.emit_votes`가 켜져 있을 때만 보낸다(기본 꺼짐). 백엔드는 구현됐고(PR #285, 아래) 프론트는 청취 화면의 투표 카드로 받는다(#279, PR #288). 투표를 받는 백엔드가 배포된 환경에서 켠다 — 그 전의 백엔드는 모르는 이벤트를 격리한다. 꺼져 있으면 `dj_vs_listeners`는 지금처럼 주제 토크로 대체된다. `last_song`은 아직 없다. **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다가(#157), 코너를 폐지하기로 해 2026-12-01에 껐다(#404).**
- **창을 여는 시각은 기준 세그먼트의 `segment.started`가 싣는 `started_at`이다** — 청취자가 그 멘트를 듣기 시작하는 시각(재생 시작 + 방송 지연)이다. 거기서 `window_sec` 뒤에 닫는다. 엔진은 `started_at + window_sec`을 닫히는 시각으로 보고 DJ의 말을 맞춘다: 닫히기 25초 `[예시]` 전부터 나갈 멘트는 투표를 권하지 않고 마감을 알린다. 창이 그보다 일찍 닫히면 청취자는 닫힌 뒤에 투표를 권하는 말을 듣는다.
- `vote.open`은 기준 세그먼트를 제출하기 **전에** 보낸다(`corner.changed`와 같다). 선택지는 항상 두 개이고, `counts`의 키는 `options`의 문자열 그대로다. 표가 없으면 `counts`의 값이 모두 0이다. 엔진은 `total`을 쓰지 않는다.
- **기준 세그먼트가 재생 전에 버려지면** (C4 `[엔진 구현 — 백엔드 확인 대기]`) 백엔드는 그 투표를 열지 않고 버린다. 새 이벤트는 없다 — 엔진은 `segment.discarded`로 알고 그 고민을 다음 차례로 되돌린다.
- **창이 열린 뒤 코너가 바뀌면** (코너·형식·페르소나 버튼) 백엔드는 창을 예정대로 닫고 `vote.result`를 보낸다. 엔진은 접은 투표의 결과를 무시한다.
- **결과가 늦으면** 엔진은 기준 세그먼트의 `segment.started` 시각 + `window_sec` + 10초 `[예시]`까지 기다린다. 넘으면 결과 없이 DJ의 선택만 말하고 다음으로 가며, 그 라운드는 점수에 넣지 않는다. 늦게 온 결과는 무시한다. `segment.started`를 받지 못하면 제출 뒤 120초를 재생 시작으로 본다.
- 한 청취자 한 표 — 중복 방지는 백엔드가 `requester_ref`로 한다. `vote.result`가 재전달되면 엔진은 `vote_id`로 한 번만 반영한다.
- 엔진은 투표 창이 열린 동안 방송이 비지 않도록 다른 단계(DJ 이야기, 곡)와 겹쳐 연다. DJ의 선택은 결과를 보기 전에 정해 저장한다.
- 투표한 청취자의 입력 상태(`collected`)는 백엔드가 직접 표시해도 된다 — 엔진이 표마다 `request.state`를 보내지 않는다.
- **백엔드 구현 (2026-11-14, #279)** — `vote.open`(계약 v1·v2 봉투 모두)을 기준 세그먼트별로 들고 있다가 그 세그먼트의 `segment.started`(청취자 기준 재생 시작 = `started_at`)에 열고, `started_at + window_sec`에 닫아 `vote.result`(`contract_version` `"2"`)를 한 번 보낸다. 선택지는 정확히 두 개이고 서로 달라야 하며, `window_sec`는 10~600초다. 기준 세그먼트가 버려지거나(코너·페르소나·형식 버튼, `segment.discarded`) 인코딩에 실패하면 그 투표는 열지 않는다. 창이 열린 뒤 코너가 바뀌어도 예정대로 닫는다. 표는 `requester_ref`와 같은 로그인 사용자 기준 한 표다. 열린 동안 화면에는 표 수를 내리지 않고 닫힌 뒤 60초 동안 결과를 보여 준다. `last_song`의 결과 곡을 `track.queued`(`source: "vote"`)로 보내는 부분은 아직 없다.

### 10.9 `segment.insert_before` (E→B, 신설 `[실험 조건 후보]` `[확정 전 — M6 별도 작업]`)

지연 결합(RQ-B 실험 조건)용이다. 엔진이 5~10초짜리 인용 세그먼트를 만들어, 백엔드 큐에서 아직 `MIXING`에 들어가지 않은(`GENERATED`) 세그먼트 **앞에** 끼워 달라고 요청한다.

```json
{"segment": {"...": "segment.submitted와 같은 형식"}, "before_segment_id": "seg_9be9401b85d7"}
```

- **백엔드 검토 (PR #101)** — 구현 가능하지만 현재 미지원. 큐에서 다음 세그먼트를 고르는 것과 삽입이 동시에 일어나지 않게 제어해야 하므로, **수락·거절 응답과 중복 처리 계약을 먼저 정하고 M6에서 별도 작업으로** 진행한다.
- 거절되면 엔진은 그 인용 세그먼트를 **버린다**(늦게 나간 인용은 의미가 없다 — CORNER_DESIGN U13). 입력은 창이 남아 있으면 풀로 되돌린다.
- 응답 계약 초안 `[확정 전]` — 백엔드가 `segment.insert_result {"segment_id", "accepted": true|false, "reason"}`(B→E)를 보낸다. 같은 `segment.id`의 삽입 요청이 재전달되면 백엔드는 처음 결과를 다시 보내고 두 번 넣지 않는다. 엔진은 응답이 오기 전까지 그 입력을 `selected`로 두고, 일정 시간(예: 5초 `[예시]`) 안에 응답이 없으면 거절로 본다.
- 이 이벤트가 생기기 전에는 RQ-B를 버퍼 크기 단일 변수(선결합만)로 진행한다(기획서 10장).

### 10.10 엔진 구현 순서

1~3은 구현했고 4는 하지 않았다.

1. `station.created` 추가 필드 (M3 — 형식·클락)
2. `request.arrived` `kind`·`nickname`, `request.state` 새 값, `segment.submitted` `input_refs`·`reflection_levels`·`kind: glue`, `segment.started` 처리, `state.transition` `PUBLISHED` 처리(방송 맥락), `corner.changed`, `selected` 이후 취소 (M4 — 입력 반영)
3. `vote.open`/`vote.result` (M5)
4. `segment.insert_before`·`segment.insert_result` (M6 — 별도 작업)

- 단계마다 이 장에서 해당 항목을 확정하고 GitHub 이슈로 백엔드와 맞춘다. 확정하면 `[확정 전]` 표시를 지우고 v1 본문(1~9장)으로 옮긴다.

**v1에서 v2로 넘어가는 순서** (#157, 2026-11-12 합의) — 어느 시점에 배포해도 깨지지 않게 받는 쪽을 먼저 넓힌다.

1. 백엔드: 엔진→백엔드 이벤트를 `contract_version` 1·2 둘 다 받게 배포한다. — **구현 (2026-11-14)**: `segment.submitted`의 `input_refs`·`reflection_levels`, 10.4절의 v2 상태 값과 `reflected`의 `segment_id`·`started_at`, `corner.changed`의 `format`을 받는다. v2 세그먼트는 요청 상태를 송출 상태로 바꾸지 않고, `input_refs`의 모든 `story_id`를 읽힘 처리한다
2. 엔진: 보내는 버전을 2로 올린다. 설정 `transport.contract_version`(환경변수 `ONAIR_CONTRACT_VERSION`이 먼저다)이고 기본값은 1이다. 값을 올리면 `segment.submitted`가 `input_refs`·`reflection_levels`로, `request.state`가 10.4절의 v2 값으로 나가고 envelope의 `contract_version`이 `"2"`가 된다. 문제가 생기면 1로 되돌린다.
3. 백엔드·프론트: `request.arrived`를 v2로 바꾼다. 엔진은 `kind`의 `chat`·`message`와 v1의 `story`를 이미 모두 받고(#168), 받는 이벤트의 `contract_version`은 가리지 않는다. — **백엔드 구현 (2026-11-14)**: 백엔드가 보내는 `request.arrived`(신청곡 한마디 포함)는 `contract_version` `"2"`이고, 플레이어 채팅창이 아직 보내는 v1 `kind` `story`는 `chat`으로 바꿔 보낸다(엔진이 이미 채팅으로 읽던 값이라 동작은 같다). 저장된 요청 기록의 `kind`는 그대로다. 프론트가 `chat`을 직접 보내도록 바꾸는 것은 4단계 전에 하면 된다
4. 양쪽에서 v1 처리를 지운다.

### 10.11 확정 전 항목 (PR #101 백엔드 리뷰 기준)

| # | 항목 | 정할 때 | 관련 |
|---|---|---|---|
| C1 | `selected` 이후 취소 — 제출 전 결과 폐기·재생성 범위, 제출 후 백엔드가 세그먼트를 뺐을 때 엔진 통보 방식. 엔진 안: 제출 전은 10.1.1절대로, 제출 후는 `segment.discarded` (2026-11-12, 백엔드 확인 대기) | M4 | 10.1.1 |
| C2 | ~~입력별 반영 단계 `reflection_levels` 형식~~ **확정 2026-11-12** — 입력별 정수 1~4 | M4 | 10.5 |
| C3 | ~~`corner.changed` — 기준 세그먼트가 폐기·교체될 때 처리, 화면과 엔진 계약이 어긋나는 동안의 UI 안내~~ **확정 2026-11-12** — 송출되지 않으면 이전 코너 유지, 안내 문구는 두지 않는다 | M4 | 10.7 |
| C4 | `vote.open` — 기준 세그먼트가 폐기될 때, 결과가 늦을 때 엔진 대기 상한. **엔진 구현 (#279)** — 폐기되면 백엔드가 투표를 열지 않고 엔진이 `segment.discarded`로 고민을 되돌린다, 상한은 재생 시작 + `window_sec` + 10초. 백엔드 확인 대기 | M5 | 10.8 |
| C5 | `segment.insert_before` — 수락·거절 응답(`segment.insert_result`), 중복 처리, 큐 선택과의 동시성 제어 | M6 | 10.9 |

결정된 것: `segment.started`는 모든 세그먼트에 보내고 입력 없는 통보는 엔진이 무시한다, 상태는 받은 시점에 바꾸되 지표는 `started_at`으로 계산한다, 재전달은 `segment_id` 단위로 멱등 처리한다(10.6).

### 10.12 TTS 제공자 전환 — Gemini TTS (2026-10-30)

TTS를 Cartesia에서 Gemini TTS(`gemini-3.8-flash-tts`)로 바꾼다(선정 기준을 persona 반영 가능성으로 바꿈). 설계는 [persona.md](persona.md) 9.3절. 제공자 전환과 보이스 목록은 구현했다(#153). 아래의 `voice_style`·`voice_description` 필드와 voice design REST는 만들지 않았다 — 말투 지시는 새 필드 없이 `style.energy`로 정한다(#369).

**persona 필드**

| 필드 | 변경 | 제한 `[예시]` | 엔진에서 쓰는 곳 |
|---|---|---|---|
| `persona.voice` | 값이 **Gemini 보이스 ID**로 바뀐다 — 보이스 라이브러리 ID(예: `kore`, `ko-kr-podcaster-1`) 또는 voice design으로 만든 `voice_...` ID | 엔진 보이스 목록 또는 엔진이 만든 보이스 중에서 | TTS 호출, 접착 요소 사전 렌더링 |
| `persona.voice_style` | **추가** (선택) | 0~60자 | TTS 스타일 지시 — 목소리 기본 톤. 코너 스타일과 합쳐 쓴다 |
| `persona.voice_description` | **추가** (선택) | 0~200자 | voice design 입력 기록. 엔진은 방송 중에 쓰지 않고 계측 사본에만 남긴다 |

- 필드 추가지만 엔진 스키마(`Persona`)가 모르는 필드를 거부하므로(`extra="forbid"`), **엔진이 먼저 새 스키마를 배포**한 뒤 백엔드가 보낸다.
- 기존에 저장된 Cartesia 보이스 ID persona는 Gemini에서 쓸 수 없다. 엔진은 `station.rejected`(`unknown_voice`)로 돌려보낸다 — 전환 시 백엔드 DB의 기존 persona를 기본 보이스로 바꾸거나 다시 고르게 한다 `[확정 전: 이전 방식]`.

**엔진 REST**

| endpoint | 변경 |
|---|---|
| `GET /v1/voices` | 응답 형식 그대로, 원천만 Gemini 보이스 라이브러리로 바뀐다(`provider: "gemini"`, 구현 #153). `native`는 한국어 표시 보이스(117개, 2026-11-02 실측)이고, `native_only=false`면 전체(2,114개)다. 다른 언어로 표시된 보이스도 한국어를 읽을 수 있어 검증은 전체 목록으로 한다. `gender` 값은 `female`·`male`·`neutral`이다. 미리 듣기 샘플 URL 추가 여부 `[확정 전]` |
| `POST /v1/personas/drafts` | 초안에 `voice_description`·`voice_style`이 들어간다. 폼의 `voice`는 선택이 된다 — 비우면 호스트가 초안을 고른 뒤 정한다 |
| `POST /v1/voices/design` | **신설** (권장 이름) — `{"description", "gender"?}` → `200 {"voice", "sample_audio_ref"}`. 엔진이 Gemini voice design(언어 `ko-KR`)을 호출하고 샘플 오디오를 공유 오디오 루트(5장)에 둔다. `422` 설명 L0 위반, `503` TTS 사용 불가. 저장형·비저장형 처리는 [persona.md](persona.md) 9.3절 `[확정 전]` |
| `POST /v1/personas/check` | 보이스 검사 대상에 엔진이 만든 `voice_...` ID를 포함한다 |

**오디오** — Gemini 출력은 WAV(24kHz, mono, 16-bit)라 `audio_ref` 확장자가 `.wav`가 된다. 백엔드 FFmpeg가 HLS로 변환할 때 정규화하므로(5장) 처리 방식은 그대로다.

