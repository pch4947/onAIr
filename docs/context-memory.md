# 컨텍스트 유지 설계

> **한 줄 요약** — **실제로 송출된 것**만 채널(방)별 하나의 기록에 남기고, 그 기록에서 **프롬프트용 요약**과 **분석용 로그** 두 개의 뷰를 뽑는다. 프롬프트에는 전체 기록이 아니라 요약 + 최근 N개만 넣는다.

- 관련 문서: [persona.md](persona.md) (표현 층과 기억 층), [CORNER_DESIGN.md](CORNER_DESIGN.md) (입력 상태 머신·반영 단계 — 9절), [PROJECT_PLAN.md](PROJECT_PLAN.md) (기획서 rev.13 — 4.2 요청 반영의 정의, 5.1 persona·context 관리, 8장 연구 설계 초안), [ENGINE_ARCHITECTURE.md](ENGINE_ARCHITECTURE.md) (4.4 방송 맥락, 7장 계측), [ENGINE_REDIS_CONTRACT.md](ENGINE_REDIS_CONTRACT.md)
- 표기: `[예시]` = 팀 합의 전 예시값, `[미정]` = 결정되지 않은 선택, **권장 이름** = 코드에 아직 없는 이름
- 코드 기준: `main` (2026-12-10 확인).
- **결정 (2026-10-08, 팀 회의)**: 송출 기준 시점은 **`PUBLISHED`**(3.1절), 요청의 성격(`intent`) 판정은 **규칙 기반**(5절 — 규칙은 초안), persona 저장소는 백엔드 신규 DB이고 송출 이력·요약은 엔진 SQLite(3.2절).

## 현재 구현 상태

| 항목 | 상태 | 근거 (코드) |
|---|---|---|
| 직전 멘트를 프롬프트에 넣기 (Working) | **부분 구현** | [pipeline/pipeline.py](../apps/engine/src/onair_engine/pipeline/pipeline.py) `GenerationPipeline._recent: deque[str]`(maxlen = `StationConfig.recent_segments`, 기본 8)와 `_with_context()`. 요약 없이 대본 원문을 그대로 넣는다. 대본이 L2를 통과하면 바로 넣는다 — 합성을 기다리면 동시에 만드는 다음 멘트가 앞 멘트를 모르고 쓴다(#262). 대본은 한 번에 하나씩 쓴다 |
| 송출 이력 (Episodic) | **부분 구현** | 송출된 대본은 엔진 SQLite `aired_log`에 남는다(#167). 방송에 나간 청취자 이야기는 [inputs/callbacks.py](../apps/engine/src/onair_engine/inputs/callbacks.py)가 들고 있다가 엔딩 돌아보기에 쓴다. 설계의 `AiredHistory` 하나로 묶지는 않았다 |
| 기록 기준 = 실제 송출 | **부분 구현** | `PUBLISHED`를 받으면 대본을 `pending_air`에서 `aired_log`로 옮긴다(#167). 프롬프트 맥락은 아직 생성 기준(`_recent`)이다 — 버퍼만큼 앞서 만들므로, 송출 기준으로 바꾸면 방금 만든 대본을 모르고 반복하게 된다. 맥락 설계와 함께 바꾼다 |
| 결정 로그 | **구현됨** | [telemetry.py](../apps/engine/src/onair_engine/telemetry.py) `Telemetry` — SQLite `decision_log`, `selection_log`, `generation_log` 등 |
| 요청 기록 | **구현됨** | `input_log`(입력과 상태 전이), `selection_log`(고른 것과 고르지 않은 것), `reflection_log`(방송에 나간 시각과 반영 단계) |
| 화자별 관계 요약 (Affective) | **미구현(설계)** | — |
| 요약 갱신 | **미구현(설계)** | — |
| 채널별 독립 | **구현됨** | `GenerationPipeline`이 스테이션마다 생성되고, `Telemetry`는 모든 행에 `station_id`를 남긴다 |
| 기억 텍스트의 데이터 블록 분리 | **구현됨** | `_with_context()`가 직전 대본을 `data_block(RECENT, …)`으로 넣는다 (#38) |
| 행동 로깅·채팅 분류 | **구현됨** | 반응형·독립형은 규칙([inputs/classify.py](../apps/engine/src/onair_engine/inputs/classify.py)), 불만·농담과 주제 관련 여부는 LLM([inputs/chat_tone.py](../apps/engine/src/onair_engine/inputs/chat_tone.py))이 나눈다. 5절의 `intent` 분류와는 이름과 기준이 다르다 |
| persona·context 영속 저장소 | **부분 구현** | persona는 백엔드 Redis의 "내 DJ"(#437), 송출 대본과 방송 시점 persona 사본은 엔진 SQLite. 요약은 없다 ([persona.md](persona.md) 2.4절, 3.2절) |

---

## 1. 문제

- **LLM 호출은 무상태다.** 기록을 넘기지 않으면 같은 뉴스를 세 번 읽고, 매번 같은 오프닝을 쓴다. feat/#28 브랜치의 `_recent`가 "실 LLM이 매번 같은 인사로 시작하지 않게" 하려고 들어간 것이 이 문제의 첫 대응이다.
- **공유 스트림은 반복이 그대로 드러난다.** 모든 청취자가 같은 방송을 길게 듣기 때문에, 개인 대화형 서비스에서는 눈에 띄지 않을 반복도 여기서는 모두에게 들린다.

## 2. 기억 4층과 onAIr 대응

| 층 | 내용 | onAIr 구현 | 범위 |
|---|---|---|---|
| **Working** | 현재 대화·직전 멘트 | 프롬프트 컨텍스트 (요약 + 최근 N개) | MVP |
| **Episodic** | 실제로 **송출된** 멘트·곡·소재 + **받은 요청·화자·도달 반영 단계** | 송출 이력 — **권장 이름** `AiredHistory` (현재 `_recent`를 확장·대체) | MVP |
| **Semantic** | 캐릭터 설정·사실 | persona 명세([persona.md](persona.md)) + 소스 피드(RSS, [sources/rss.py](../apps/engine/src/onair_engine/sources/rss.py)) | MVP |
| **Affective** | **화자별 관계 요약** — 이번 방송의 요청 수, 최근 화제, 마지막 반영 시각 | 신규 — **권장 이름** `SpeakerSummary` | **세션 내만** (MVP) |

- **세션 간 장기 기억은 범위 밖이다** (F-23, COULD). 엔진 설계도 이미 "방송 간 장기 기억은 두지 않는다"로 정했다 (ENGINE_ARCHITECTURE 4.4, 확인 10). 참고로 Neuro-sama도 확인된 세션 간 장기 기억이 없다 (AI VTuber 선행 조사).
- 기억 관리 프레임워크(예: Letta)는 **쓰지 않는다** (결정 2026-10-12, [CORNER_DESIGN.md](CORNER_DESIGN.md) U14). 현재 요구(세션 내, 채널별, 요약 + 최근 N개)는 엔진 안의 작은 모듈로 충분하다.

## 3. 핵심 규칙

### 3.1 기록 기준은 "생성"이 아니라 "실제 송출"이다

- 생성됐지만 큐에서 교체되어 나가지 않은 세그먼트를 기록하면, **방송에 나가지 않은 소재를 이미 다룬 것으로 보고 걸러내게 된다.** 반대로 청취자는 들은 적 없는 내용을 DJ가 "아까 말씀드린"이라고 부를 수도 있다.
- **현재 어긋남** — `_recent`는 대본이 안전 검사를 통과하면 바로 추가된다(#262). 이야기 덩어리에서 나가지 않은 문단은 빼지만(#460), 코너 버튼 등으로 버린 멘트는 프롬프트 맥락에 남을 수 있다.
- **필요한 것** — 백엔드의 `state.transition` 이벤트(`{"segment_id", "state": "PUBLISHED", "at"}`)를 엔진이 받아 처리해야 한다. 엔진은 이 이벤트로 `aired_log`를 쓴다(#167).
- **송출 기준은 `PUBLISHED`다** (결정 2026-10-08). 세그먼트가 공개된 시점을 "방송에 나갔다"로 본다 — 늦게 들어온 청취자도 그 시점부터 들을 수 있기 때문이다. `PLAYED`는 계측(재생 완료 시각)에만 쓴다.
- 송출 확인 전까지 생성 완료 세그먼트는 **권장 이름** `pending_air` 상태로 따로 들고 있다가, 송출 이벤트가 오면 이력으로 옮긴다. 교체·취소되면 버린다.

### 3.2 기억 층과 결정 로그는 원천이 같다

- 기억 층(무엇이 나갔고 누가 무엇을 요청했나)과 결정 로그(편성 관리자가 무엇을 골랐나)는 같은 사건의 기록이다. **저장소를 따로 두지 않는다.**
- **하나의 기록에서 두 개의 뷰를 뽑는다.**
  - **프롬프트용 요약** — 요약 + 최근 N개 (4절)
  - **분석용 로그** — 반영 단계 도달 시각, 선별 여부 등 (5·6절)
- 현재 `Telemetry`의 SQLite가 분석용 로그 쪽 원천이다. **송출 이력도 같은 SQLite의 테이블로 둔다** (결정 2026-10-08 — persona 원본만 백엔드 DB에 있고, 방송 중 기억은 엔진이 갖는다, [persona.md](persona.md) 2.4절).

### 3.3 소비자는 둘이다

| 소비자 | 쓰는 것 | 용도 |
|---|---|---|
| **편성 관리자** (`Scheduler`, `CornerRun`, `QuoteSelector`) | 최근 송출 곡·뉴스 항목 ID, 화자별 마지막 반영 시각 | 방금 튼 곡이나 읽은 뉴스를 다시 고르지 않기, 다양성 우선 선별 기준(아직 인용되지 않은 사람 우선) 계산 |
| **ScriptWriter** (권장 이름, 현재 `_with_context`) | 요약 + 최근 N개 멘트 | 시스템 프롬프트 6번 블록 ([persona.md](persona.md) 4절) |

- 곡은 백엔드가 고른다(YouTube, [ENGINE_REDIS_CONTRACT.md](ENGINE_REDIS_CONTRACT.md) 3.4절). 엔진은 `track.queued`로 받은 곡 정보를 송출 이력에 남겨, 다음 멘트에서 "방금 들은 곡"을 언급하는 재료로 쓴다. `BriefingCorner.gather()`는 항상 RSS 최신 3개를 읽는다 — 송출 이력을 보지 않는다.
- 게시판 사연([ENGINE_REDIS_CONTRACT.md](ENGINE_REDIS_CONTRACT.md) 3.5절)도 사연 코너가 고를 때 송출 이력을 본다 — 이미 읽은 사연을 다시 고르지 않는다.

### 3.4 기록은 채널(방)별로 독립이다

- 한 방의 기억이 다른 방 프롬프트에 섞이면 안 된다. 스테이션마다 `GenerationPipeline`이 따로 생성되는 현재 구조(`StationEngine`)를 유지하고, 송출 이력도 `station_id` 단위로 둔다.

## 4. 컨텍스트 예산

- 프롬프트에는 전체 기록이 아니라 **요약 + 최근 N개**만 넣는다.
  - N: `[예시]` 8 — 현재 `StationConfig.recent_segments` 기본값. ENGINE_ARCHITECTURE 4.4는 "프롬프트 길이·대본 품질 실측 후 조정"으로 정해 두었다.
  - 요약 길이 상한: `[미정]` (기획서 5.1 "누적 context는 요약하고 길이를 제한한다")
- **비용과 생성 지연이 함께 줄어든다.** 프롬프트 길이에 비례해 입력 토큰 비용과 생성 지연이 늘기 때문이다. 버퍼 기준값을 단계별 실측으로 정하는 만큼(기획서 5.5, F-31), 프롬프트 길이도 그 실측 조건에 포함한다.
- **요약 갱신 — 제안**
  - **언제**: 코너 경계마다 `[예시]`. 코너 경계는 편성 관리자가 이미 아는 지점이고, 한 코너 안의 멘트는 최근 N개로 덮인다.
  - **누가**: 백그라운드 저비용 LLM 호출 `[예시]`. 방송 생성 경로(`GenerationPipeline.run`)와 분리해, 요약이 늦어도 대본 생성이 기다리지 않게 한다. 요약이 아직 없으면 이전 요약을 그대로 쓴다.
  - **무엇을**: 최근 N개 밖으로 밀려난 멘트 + 이번 코너에서 다룬 요청·화제. 실패해도 방송은 멈추지 않는다(요약 없이 최근 N개만 사용).
- **저장 후 재사용** — persona와 요약된 context는 저장해 두고 재사용한다 (1차 멘토링 멘토). 엔진 재기동 시 같은 방송을 이어갈 때 요약을 다시 만들지 않기 위해서다.

## 5. 반영 ④단계를 위한 데이터

입력마다 다음 필드를 기록한다. 이 기록이 ④단계(회상)의 재료이자, `L_ui`·`L_reflect`·`quote_age` 산출과 RQ-A (a)/(b)/(c) 집단 분류의 원천이다(F-30). 2026-10-12 재설계로 상태는 입력 상태 머신([CORNER_DESIGN.md](CORNER_DESIGN.md) 9.3절)을 따르고, 엔진 계측에서는 `input_log`·`selection_log`가 이 기록을 맡는다([ENGINE_ARCHITECTURE.md](ENGINE_ARCHITECTURE.md) 7장).

| 필드 | 의미 | 현재 코드 |
|---|---|---|
| `request_id` | 요청 ID (백엔드 발급) | `ListenerRequest.request_id` — 있음 |
| `speaker_id` | 화자 | `ListenerRequest.requester_ref` — **있음 (이름 다름).** 새 이름을 만들지 않고 `requester_ref`를 쓰는 것을 권장 |
| `text` | 요청 본문 | `ListenerRequest.body` — **있음 (이름 다름).** `body` 유지 권장 |
| `received_at` | 수신 시각 | `ListenerRequest.received_at` — 있음 |
| `kind` (proactive \| reactive) | 방송 흐름을 바꾸려는 요청인지(proactive), 이미 나온 내용에 반응한 것인지(reactive) | **충돌** — 기존 `ListenerRequest.kind`는 입력 종류(v1 `story`\|`mood`\|`song`, v2 `chat`\|`message`\|`song_request`)이고 백엔드 계약에도 쓰인다. **권장 이름** `intent`로 분리 |
| `state` / 전이 시각 | 입력 상태(pooled·inboxed·selected·reflected·expired 등) — 최종이 `expired`면 RQ-A (b) | 일부 — `request_log`에 v1 상태 전이만 있음 |
| `routed_at` | 라우팅 결과 통보 시각 — `L_ui` 계산 | 없음 |
| `mentioned_at` | ① 언급 재생 시각 | 없음 |
| `reacted_at` | ② 리액션 재생 시각 | 없음 |
| `schedule_changed_at` | ③ 흐름 변경(화제 전환·신청곡·투표 결과) 재생 시각 | 없음 |
| `recalled_at` | ④ 회상 재생 시각 | 없음 |
| `max_level_reached` | 도달한 최고 단계 (0~4) | 없음 |

- ①~④ `*_at` 필드는 **재생 시작 시각**이다. 엔진은 세그먼트 제출 시 반영한 입력을 붙이므로(v1 `request_ref`, v2 `input_refs`), 백엔드의 `segment.started`(서버 방송 시간상 재생 시작, v2 — [ENGINE_REDIS_CONTRACT.md](ENGINE_REDIS_CONTRACT.md) 10.6절)와 조인하면 계산할 수 있다. 청취자 기기 기준이 아니라 서버 방송 시간 기준이고, 인용 구절이 아니라 세그먼트 단위다. 기억(3.1)의 기준이 `PUBLISHED`인 것과 다르다 — 기억은 "방송에 나갔는가", 반영 시각은 "언제 재생되기 시작했는가"를 본다.
- **화자별 요약(Affective)은 이 기록에서 파생한다.** 별도 저장소를 두지 않고, `requester_ref`로 묶어 "이번 방송의 요청 수, 최근 화제, 마지막 반영 시각"을 계산한다.
- **`intent`는 규칙으로 판정한다** (결정 2026-10-08). 규칙 내용은 아직 초안이다 — 아래는 출발점이며 실제 채팅 로그로 다듬는다 `[예시]`.

  | 순서 | 조건 | 판정 |
  |---|---|---|
  | 1 | `kind`가 `song_request` (신청곡) | proactive |
  | 2 | 요청 동사·표현이 있다 — "틀어", "들려", "읽어", "해주세요", "신청", "궁금" 등 | proactive |
  | 3 | 직전에 송출된 멘트·곡(최근 60초 `[예시]`)의 핵심어와 겹치는 단어가 있다 | reactive |
  | 4 | 짧은 감탄·반응 — "ㅋㅋ", "와", "좋아요", "ㄹㅇ" 등만으로 이루어졌다 | reactive |
  | 5 | 위에 해당 없음 | reactive (기본값) |

  - 규칙은 코드가 아니라 데이터 파일로 둔다(안전 룰 `safety_rules.yaml`과 같은 방식) — 실측하며 고치기 쉽게.
  - 규칙의 정확도는 6절의 채팅 분류와 같은 방식으로 확인한다 — 무작위 100건을 사람이 따로 분류해 일치도를 본다.
  - 게시판 사연은 방송 흐름과 무관하게 미리 쓴 글이므로 판정하지 않는다 (분류: `board`).
- ④단계 생성: `closing` 코너의 돌아보기 단계에서 편성 관리자가 송출 이력 중 반영된 입력 1~2건을 골라 job에 담는다([CORNER_DESIGN.md](CORNER_DESIGN.md) 7.2절). LLM이 기억에서 알아서 꺼내게 하지 않는다 — "고르는 것은 규칙, 말하는 것은 LLM" ([persona.md](persona.md) 1.1).

## 6. 로깅 지표 (멘토: 설문보다 로깅)

설문 응답은 누락·성의 없는 응답으로 흔들리므로, 로깅 기반 지표를 1차 근거로 둔다 (1차 멘토링 멘토, 기획서 10장 "설문 응답 신뢰도").

- **행동 지표** (F-32)
  - 요청 후 이탈 시간
  - 재요청 빈도
  - 채팅 빈도 변화
  - 청취 유지 시간
  - 수집 위치는 웹 플레이어(기획서 9장)이며, 엔진 기록과는 `request_id`·`requester_ref`로 조인한다.
- **채팅 6범주 분류** — 긍정 / 부정 / 질문·명령 / 일반 반응 / 시청자 간 대화 / 기타
  - LLM으로 분류하고, **무작위 100건은 사람이 따로 분류해 Cohen's κ로 신뢰도를 보고**한다.
  - 분류는 사후 분석으로 돌리고 방송 생성 경로에는 넣지 않는다 `[예시]` — 생성 지연에 영향을 주지 않기 위해서다.
- **설문** (F-33) — 곡 전환 구간에 **요청자 개인 UI 오버레이로만** 띄운다. 공유 방송은 한 사람의 응답을 기다릴 수 없다. 멘토가 제안한 "응답해야 다음으로" 방식은 채택하지 않는다 (기획서 6.2 F-33 설계 메모).

## 7. 안전과 기억

- **기억에 저장된 청취자 텍스트도 프롬프트에 다시 들어갈 때 데이터 블록으로 분리한다.** 과거 채팅을 통한 **지연된 인젝션**을 막기 위해서다. 요청 당시에는 무해해 보이던 문장이, 나중에 요약·재언급으로 시스템 프롬프트에 들어가면 지시로 해석될 수 있다.
  - `_with_context()`는 직전 대본을 데이터 블록으로 넣는다 (#38). 대본은 LLM 산출물이지만 청취자 사연을 인용할 수 있기 때문이다 ([persona.md](persona.md) 4절 8번).
  - 요약 생성 호출에도 같은 규칙을 적용한다. 요약 결과는 L2 출력단 검사를 거친 뒤 저장한다 `[예시]`.
- **거부(REJECTED)된 요청은 기억 요약에 넣지 않는다.** L0~L2 어느 단계에서 거부됐든 송출되지 않았으므로 3.1의 기준으로도 기록 대상이 아니다. 분석용 로그(`request_log`)에는 거부 상태가 남는다.
- 안전 계층은 기억 층의 어떤 내용으로도 우회되지 않는다 ([persona.md](persona.md) 5.1).
