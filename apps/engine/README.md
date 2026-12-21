# onAIr 대본 엔진 (`apps/engine`)

편성 관리자가 방송 형식(음악·사연토크)의 클락과 코너 정의에 따라 LLM 대본을 생성하고 TTS 오디오를 백엔드에 제출하는 파트입니다.

- 설계 문서: [docs/ENGINE_ARCHITECTURE.md](../../docs/ENGINE_ARCHITECTURE.md), [docs/CORNER_DESIGN.md](../../docs/CORNER_DESIGN.md)
- 현재 상태: 형식·클락·코너 편성, 청취자 입력 라우팅과 선별, 투표, DJ 선곡까지 구현했습니다. 실험용 기능(지연 결합, 위치 삽입)은 만들지 않았습니다. 더미 어댑터는 키 없는 테스트·폴백용입니다.
- 뉴스 형식과 DJ 대 청취자 코너는 2026-12-01에 폐지했습니다(#404). 새 방송에서는 고를 수 없고, 아래 설명과 코드는 로컬 실행과 되살릴 때를 위해 남겨 두었습니다.

## 시작하기

```bash
cd apps/engine
python -m venv .venv
.venv\Scripts\activate        # Windows (bash: source .venv/Scripts/activate)
pip install -e ../../packages/onair_schema   # 백엔드와 같이 쓰는 persona·station.created 스키마
pip install -e ".[dev,redis,api]"   # redis: Redis 전송, api: 엔진 REST
Copy-Item .env.example .env   # bash: cp .env.example .env
```

### API 키 (`.env`)

LLM·TTS 키는 `apps/engine/.env`에 넣습니다. 엔진이 시작할 때 읽고, 이미 설정된 OS 환경변수가 우선합니다(백엔드 `apps/backend/.env`와 같은 방식). `.env`는 커밋되지 않습니다. 키 목록은 [.env.example](.env.example)에 있습니다.

```ini
OPENAI_API_KEY=sk-...
GOOGLE_TTS_API_KEY=...
```

더미 LLM·TTS만 쓸 때는 키가 필요 없습니다.

## 실행

```bash
onair-engine --config config/station.example.yaml --max-segments 6 --demo-request "요즘 잠이 안 와요"
```

- 기본 전송은 stdout이라 세그먼트 제출이 `SUBMIT {...}` JSON 라인으로 출력됩니다. 백엔드에 보내려면 아래 [Redis 전송](#redis-전송)을 씁니다.
- 생성된 오디오는 `var/audio/`, 계측 로그는 `var/engine_metrics.sqlite`에 쌓입니다.
- `--max-segments` 없이 실행하면 엔딩까지 진행한 뒤 끝납니다 (Ctrl+C로 중단).
- 곡은 백엔드가 `track.queued`로 알려 준 곡을 소개합니다(`music_ref`). 곡 길이만큼 버퍼가 차므로 다음 멘트까지 기다립니다.
- 로컬 실행은 백엔드 곡이 없으면 더미 곡 이름으로 소개 멘트만 만듭니다(`music_ref`로 보내지 않고 방송 시간에도 넣지 않음). 운영(`--serve`)은 더미 곡을 쓰지 않습니다 — 등록된 곡이 없으면 곡 소개 코너를 건너뛰고, 음악 형식은 곡이 들어올 때까지 기다립니다. 설정 파일 `pipeline.dummy_tracks`로도 끌 수 있습니다.
- 생성된 대본은 `SCRIPT seg_xxx [코너] 대본...` 라인으로 함께 출력됩니다.
- 방송 형식은 설정 파일 `station.format` 또는 `--format music|talk|news`로 고릅니다. 코너와 순환 틀은 [config/formats/](config/formats/)에 있습니다 — 코너를 고치거나 더할 때 코드는 건드리지 않습니다.
- 데모 요청은 채팅 인용을 허용하는 첫 단계(사연토크면 오프닝의 코너 예고)에서 인용됩니다. 뉴스 형식은 청취자 입력을 방송에 반영하지 않습니다.
- 게시판 사연이 없으면 사연 코너는 주제 토크로 대체되고, 문자가 없으면 문자 소개를 건너뜁니다. 뉴스 형식은 [config/news_feeds.yaml](config/news_feeds.yaml)의 RSS 피드에서 고른 분야만 수집합니다. 수집에 실패하면 기사 코너를 건너뜁니다. 피드를 넣기 전에 매체의 이용 조건을 확인하세요.

### 더미 대본을 실제 음성으로 듣기

더미 LLM은 단계별로 방송처럼 들리는 고정 대본을 반환합니다. `--tts edge`를 주면 Microsoft Edge 온라인 TTS(API 키 불필요, 인터넷 필요)가 대본을 한국어로 읽어 mp3로 저장합니다.

```bash
pip install -e ".[tts]"
onair-engine --tts edge --max-segments 15 --demo-request "요즘 잠이 안 와요"
```

- 오디오: `var/audio/st_local_dev/seg_xxx.mp3` (코너 콜 같은 접착 문구는 `glue/`)
- 보이스 변경: 설정 파일 `pipeline.tts_voice` (기본 `ko-KR-SunHiNeural`, 남성 `ko-KR-InJoonNeural`)
- API 키 없이 듣는 청취 테스트용 어댑터입니다. 비공식 엔드포인트이므로 운영에는 쓰지 않습니다 (운영은 Gemini).

### Gemini TTS (운영 — 2026-10-30 확정)

1. [Google AI Studio](https://aistudio.google.com/apikey)에서 API 키를 만들어 `.env`의 `GEMINI_API_KEY`에 넣습니다. Gemini LLM 어댑터와 같은 키입니다.
2. 보이스 목록을 보고 쓸 보이스 ID를 고릅니다.
3. 설정 파일 `pipeline.tts_voice`에 그 ID를 넣고 실행합니다. 비우면 `kore`로 합성합니다 (운영에서는 방마다 `persona.voice`를 씁니다).

```powershell
onair-engine --list-voices          # ID<탭>이름<탭>성별<탭>한국어 여부
onair-engine --tts gemini --max-segments 15 --demo-request "요즘 잠이 안 와요"
```

- 모델은 `gemini-3.8-flash-tts`, 출력은 WAV(24kHz, mono, 16-bit)입니다. 언어는 입력에서 자동 감지합니다.
- 추가 의존성은 없습니다 (표준 라이브러리 REST 호출).
- 말투 지시·쉼 태그·웃음 태그는 아래 [실제 LLM으로 대본 생성](#실제-llm으로-대본-생성)에 있습니다. 보이스 설명으로 목소리를 만드는 기능(voice design)은 없습니다. 채팅 표기(`ㅋㅋㅋ` 등)는 합성 직전에 엔진이 바꿉니다(`pipeline/normalize.py`).

### Cartesia TTS (비교 측정용)

1. [play.cartesia.ai/keys](https://play.cartesia.ai/keys)에서 API 키를 만들어 `.env`의 `CARTESIA_API_KEY`에 넣습니다.
2. 설정 파일 `pipeline.tts_voice`에 Cartesia 보이스 ID를 넣고 실행합니다. 기본값은 없습니다.

```powershell
onair-engine --tts cartesia --max-segments 15 --demo-request "요즘 잠이 안 와요"
```

- 모델은 날짜 고정 스냅샷 `sonic-3.6-2026-08-27`, 언어 `ko`, 출력 mp3(44.1kHz 128kbps)입니다. 실험 중 모델이 바뀌지 않도록 별칭(`sonic-3.6`)을 쓰지 않습니다.
- 추가 의존성은 없습니다 (표준 라이브러리 REST 호출).
- 채팅의 `ㅋㅋㅋ`는 "엑엑엑"으로, `ㅠㅠ`·이모지는 읽지 않습니다. TTS 전 텍스트 정규화는 별도 과제입니다.

### 채팅 반영 정책

채팅은 도착할 때 규칙으로 반응형·독립형을 나누고 그 순간 방송에 나가던 것(앵커)을 기록한 뒤 풀에 쌓습니다. 인용할 수 있는 단계를 만들 때 선별기가 고릅니다 ([CORNER_DESIGN.md](../../docs/CORNER_DESIGN.md) 5.1.3, 5.7, 5.8절).

- **반응형은 분위기로만 전합니다** (2026-11-15). "맞는 것 같아요", "이 노래 좋아요"처럼 무엇에 대한 말인지가 글에 없는 반응은 한 건씩 인용하지 않고, 와 있는 반응을 모아 "공감해 주신 분이 계시네요"처럼 한 문장으로 전합니다.
  - 반응이 올라올 때 방송에 나가던 멘트(곡이 나가던 중이면 곡 이름과 곡 전에 한 말)를 프롬프트에 함께 넣어, 지금 이야기가 아니라 그 이야기에 대한 반응으로 말하게 합니다.
  - 후보 창은 `mood_window_sec`(300초), 전하는 간격은 `mood_gap_sec`(45초)입니다.
  - 질문은 반응이어도 한 건씩 인용하고 답합니다. 화제 낱말이 든 채팅("저는 수능 날 김밥 싸 갔어요")도 한 건씩 인용합니다.
- 방금 들은 말을 되묻는 채팅("그게 무슨 말이에요?")은 답만 하고 화제로 삼지 않습니다(`steer_clarify`). 인용할 때 그때 나가던 말을 프롬프트에 넣습니다.
- **불만은 받지 않고 농담은 농담으로 받습니다** (2026-11-19, CORNER_DESIGN 5.1.4절): 채팅이 들어올 때 LLM에 불만·농담·보통 가운데 무엇인지 한 번 묻습니다(`tone_judge`, `inputs/chat_tone.py`). 불만은 후보에서 빼고(`expired`), 농담은 "진지하게 답하지 않고 가볍게 받는다"를 지시하며 화제로 삼지 않습니다. 판정이 6초를 넘기거나 실패하면 보통 채팅으로 봅니다.
- **청취자에게 묻는 것은 곡 앞에서 합니다** (2026-11-19, CORNER_DESIGN 7.7.2절): 이야기 코너 뒤의 곡 소개에서 질문을 던지고, 곡이 끝나 갈 때 만드는 곡 뒤 첫 멘트가 그 질문으로 돌아와, 질문 뒤에 온 글 가운데 답인 것만 골라 받습니다(답이 없으면 DJ가 자기 답을 합니다). 간격은 `question_active_gap_sec`(300초)·`question_gap_sec`(조용할 때 600초)입니다.
- **때를 놓친 반응은 곡 뒤 첫 멘트에서 뭉쳐 전하거나 받지 않습니다** (2026-11-19, CORNER_DESIGN 5.1.5절): 채팅 성격을 묻는 호출에서 그 채팅이 혼자 뜻이 통하는 글인지(`self`), 방금 들은 말에 기대는 글인지(`talk`), 곡 감상인지(`song`)를 함께 묻습니다. 기대는 글("완전 공감이에요")은 같은 이야기 안에서만 한 건씩 받습니다. 그때를 놓친 글과 곡 감상은 곡 뒤 첫 이야기 멘트가 한 문장으로 전하고, 그 멘트가 질문의 답을 받는 차례면 전하지 않습니다. 그 자리를 놓친 반응은 받지 않습니다. 청취자가 있으면 곡 뒤 첫 이야기 멘트를 곡이 끝나 갈 때 만듭니다.
- 방송 도중에 앞서 받은 글을 다시 꺼내는 멘트("아까 ~라고 해 주셨죠")는 껐습니다(`callbacks: false`). 엔딩 돌아보기는 그대로 합니다.
- **엔딩 돌아보기는 주제에 관한 채팅만 다시 꺼냅니다** (2026-11-20, CORNER_DESIGN 7.7절): 채팅 성격을 묻는 호출에서 그 채팅이 오늘의 주제에 관한 글인지도 함께 묻고, 주제 밖 채팅("노래가 끊겼어요")은 방송에 나갔더라도 엔딩에서 돌아보지 않습니다. 판정하지 못한 채팅은 예전 규칙을 따릅니다.
- **채팅을 받는 말의 꼴을 멘트마다 돌려 씁니다** (2026-11-20, ENGINE_TUNING_LOG T-021): 예시가 "~라고 하신 분" 하나뿐일 때는 채팅 멘트의 80%가 그 꼴이었습니다. `chat_rules.yaml`의 `quote_forms`·`ask_forms`에 적은 꼴("~라는 글", "~라고 보내 주신 분", "~냐는 질문" 등)을 멘트마다 차례로 프롬프트의 예시에 넣습니다. 꼴을 더하면 인용 검사(`pipeline._ATTRIBUTION`)가 그 꼴을 알아보는지 확인해야 합니다 — 못 알아보면 받은 글을 또 받습니다. `quote_rotation: false`면 예전처럼 첫 꼴만 씁니다.
- **곡이 끝나면 방금 나간 곡부터 알립니다** (2026-11-20, CORNER_DESIGN 7.7.1절): 곡 뒤 첫 이야기 멘트의 첫 문장이 곡의 제목과 가수를 말하고, 받을 채팅·반응이 있으면 그다음에 받은 뒤 이야기로 넘어갑니다. 곡 전에 던진 질문의 답을 받는 차례에는 알리지 않습니다. 간격은 `chat_rules.yaml`의 `back_announce_every`(1 = 곡마다, 0 = 끔)입니다.
- 모든 멘트의 프롬프트에 방송 시간대(새벽·아침·…)를 알려, 새벽에 "오늘 저녁"이라고 말하지 않게 합니다.
- **같은 표현 되풀이**: 방송 전체에서 두 멘트 이상에 나온 구절(어절 3~4개 묶음, 두 어절은 세 멘트 이상)을 세어 다음 프롬프트에 "이미 여러 번 쓴 표현"으로 알립니다(`pipeline/repeats.py`). 직전 멘트 맥락은 최근 8개만 보기 때문에, 코너에 들어올 때마다 한 번씩 나오는 말은 이것으로 잡습니다. 뉴스 대본에는 쓰지 않습니다. 이야기 멘트에는 "주제를 다시 알리는 말로 시작하지 않는다"도 지시합니다.
- 수치와 표현 목록: `config/chat_rules.yaml` (설정 파일 `pipeline.chat_rules`로 경로 변경). 대부분 검증 전 임시값입니다.
- 선별 기준: 일반 방은 화제 관련성 우선, 실험용 방은 `experiment.selector`·`window_sec`.
- 지표: 계측 SQLite의 `input_log`·`selection_log`·`reflection_log`와 `telemetry.reflection_summary()`.
- 만료(`expired`)는 백엔드에 통보합니다. 반영 확정(`reflected`)은 계약 v2로 보낼 때만 통보합니다(v1은 엔진 계측에만 남습니다).

### 입력 라우팅

입력은 종류별 저장소로 갑니다 (`inputs/`). `story`·`mood`·`chat`은 채팅, `message`는 문자 inbox, `board.story`는 사연 풀, `song_request`는 곡을 기다리는 목록입니다. 형식이 받지 않는 입력은 바로 종결합니다 (뉴스의 채팅, 음악의 문자).

- **문자**: `text_corner`가 도착 순으로 낭독합니다. 대본에 글이 빠지면 한 번 되돌리고, 또 빠지면 `rejected`입니다.
- **게시판 사연**: 받은 사연을 모아 LLM으로 주제 관련도를 판정하고, 관련 있는 사연만 `story_corner` 후보로 남깁니다. LLM이 실패하면 주제와 단어가 겹치는 사연만 남기고, 더미 LLM은 모두 남깁니다. 결과는 `story_judge_log`에 기록합니다. 후보 중에서는 주제 일치, 최근 순으로 고릅니다. 제출의 `request_ref`는 `story_id`입니다.
- **신청곡 한마디**: 같은 `request_id`의 `track.queued`가 오면 곡 소개에 넣습니다.
- **계약 버전**: 엔진이 백엔드로 보내는 이벤트의 버전은 `transport.contract_version`(환경변수 `ONAIR_CONTRACT_VERSION`이 먼저)으로 정합니다. 기본값 1은 지금까지와 같은 형식입니다. 2로 올리면 `segment.submitted`가 `request_ref` 대신 `input_refs`·`reflection_levels`를 싣고, `request.state`가 `pooled`·`inboxed`·`selected`·`reflected` 같은 v2 값으로 나갑니다(계약 10.4·10.5절). 방송 동작도 하나 달라집니다 — 한 멘트에 입력을 여러 건 싣습니다(참여 강도 `high`는 채팅 2건 — 오프닝은 1건, 사연·신청곡 소개 멘트에는 채팅 1건을 함께, #267). 백엔드가 v1·v2를 함께 받게 배포된 뒤에 올리고, 문제가 생기면 1로 되돌립니다(전환 순서는 계약 10.10절). 받는 쪽은 버전을 가리지 않습니다. **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다 (#157).**
- **코너 알림**: `pipeline.emit_corner_changed`로 켜고 끕니다. `config/station.example.yaml`에서 켜 두었고, VM의 엔진 서비스가 이 파일을 읽습니다. 코드 기본값은 꺼짐입니다. `corner.changed`를 모르는 백엔드(PR #189 이전)는 이벤트를 격리하므로 그런 백엔드와는 끕니다.
- 백엔드가 모르는 상태는 바꿔 보내거나 보내지 않습니다 (`domain.wire_state`).

### 코너 변경 (#259)

테스트 화면의 코너 버튼은 백엔드를 거쳐 `segment.discarded`와 `corner.skip`으로 옵니다 (계약 3.2절).

- **`corner.skip`**: 지금 코너를 끝내고 고른 코너로 들어갑니다. 그 뒤는 원래 순환으로 돌아갑니다.
  - 생성 중이거나 아직 제출하지 않은 멘트는 내보내지 않습니다. 쓰던 곡과 입력은 되돌리고, 입력의 실패 횟수로 세지 않습니다.
  - 버린 생성은 끝까지 돌지만 새 코너가 그 자리를 기다리지 않습니다. 그동안 동시 생성이 설정값의 두 배까지 늘 수 있습니다.
  - 진입 조건을 못 채우면(문자 0건, 다음 곡 없음) 대체 코너로 가거나 건너뛰고 순환을 잇습니다. 곡 연속 방지는 적용하지 않습니다.
  - 형식에 없는 코너, 오프닝·엔딩, 엔딩이 시작된 뒤의 요청은 무시합니다.
- **`segment.discarded`**: 백엔드가 재생하지 않고 버린 멘트의 입력과 곡을 되돌리고, 그 길이를 버퍼 계산에서 뺍니다.
- 엔진 패널에는 `코너 변경 요청 · 문자 소개`, `코너 변경 무시 · … (사유)`, `미송출 멘트 3개 버림 · 입력 1건 되돌림`으로 남습니다.
- 버튼을 눌러도 재생 중인 것과 백엔드가 미리 인코딩한 분량은 그대로 나갑니다. 곡이 나가는 중이면 곡이 끝나야 바뀝니다.

### 페르소나 전환 (#261)

테스트 화면의 페르소나 버튼은 백엔드를 거쳐 `segment.discarded`와 `station.persona_changed`로 옵니다 (계약 3.2절).

- **검사**: 방 생성 때와 같은 기준으로 봅니다 — 형식, 보이스 목록, 안전 규칙(L0), 연결 멘트 문구(DJ 이름).
  - 걸리면 바꾸지 않고 이전 페르소나로 계속 방송합니다. 백엔드에 알리는 이벤트는 없고, 엔진 패널에 `페르소나 전환 거절 · 사유`가 남습니다.
  - 같은 `persona_id`가 다시 오면 무시합니다.
- **전환**: 편성 루프의 다음 차례(0.5초 안)에 대본 프롬프트와 TTS 목소리를 바꿉니다.
  - 생성 중이거나 아직 제출하지 않은 멘트는 이전 DJ의 것이라 내보내지 않습니다. 쓰던 곡과 입력은 되돌리고, 입력의 실패 횟수로 세지 않습니다.
  - 하던 말 코너는 새 DJ가 처음부터 다시 합니다. 이전 DJ가 써 둔 이야기 덩어리를 새 목소리로 잇지 않습니다.
  - 곡 소개를 만들던 중이었으면 다시 하지 않습니다. 새 DJ가 말부터 하고, 그 곡은 다음 곡 차례에 나옵니다.
  - 직전 멘트 맥락은 비웁니다. 이전 DJ의 말투가 새 DJ의 대본으로 옮아가지 않게 합니다.
  - 새 DJ는 인용 간격과 같은 청취자 연속 금지를 새로 셉니다. 같은 채팅을 다시 보내도 바로 인용할 수 있습니다.
  - 주제, 남은 방송 시간, 순환 차례, 방송된 청취자 이야기(다시 꺼내기·엔딩 돌아보기)는 그대로입니다.
- **연결 멘트**: 새 목소리로 뒤에서 다시 합성합니다. 끝날 때까지는 연결 멘트 없이 코너에 들어갑니다.
  - 문구는 형식 파일의 고정 문장입니다. 반말 DJ는 같은 자리에 적어 둔 반말 문구(`casual`)를 읽습니다(#457).
  - 합성에 실패하면 합성된 문구만 쓰고 방송은 이어집니다.
- 엔진 패널에는 `페르소나 전환 · 고요 → 번개 · 만들던 멘트 2개 버림`, `연결 멘트 9개 다시 합성 · 14.2초`로 남습니다.
- 받은 persona는 계측(`station_log`의 `station.persona_changed`)에 사본으로 남습니다.
- 버튼을 눌러도 재생 중인 것과 백엔드가 미리 인코딩한 분량은 이전 DJ의 목소리로 나갑니다. 곡이 나가는 중이면 곡이 끝나야 새 DJ가 들립니다.

### 형식 전환 (#260)

테스트 화면의 스테이션 버튼은 백엔드를 거쳐 `segment.discarded`와 `station.format_changed`로 옵니다 (계약 3.2절).

- **검사**: 방 생성 때와 같은 기준으로 봅니다 — 형식, 그 형식에서 고를 수 있는 코너, 분야.
  - 걸리면 바꾸지 않고 이전 형식으로 계속 방송합니다. 엔진 패널에 `형식 전환 거절 · 사유`가 남습니다.
  - 지금과 같은 형식·코너·분야가 다시 오면 무시합니다.
- **전환**: 편성 루프의 다음 차례(0.5초 안)에 클락과 코너 정의를 새 형식으로 바꿉니다.
  - 오프닝은 다시 하지 않고 새 형식의 순환으로 들어갑니다. 음악 형식은 곡보다 아티스트 이야기를 먼저 합니다(형식 파일의 `entry_corner`).
  - 생성 중이거나 아직 제출하지 않은 멘트는 내보내지 않고, 쓰던 곡과 입력을 되돌립니다.
  - 페르소나, 주제, 남은 방송 시간, 이야기 갈래, 방송된 청취자 이야기는 그대로입니다.
- **입력**: 새로 오는 입력은 새 형식의 계약으로 받습니다. 뉴스는 청취자 입력을 반영하지 않고, 음악은 문자를 받지 않습니다.
  - 쌓여 있던 입력은 그대로 둡니다. 문자·사연·신청곡은 그것을 읽는 형식으로 돌아오면 쓰이고, 채팅은 인용 창이 지나면 만료됩니다.
  - 게시판 사연(`board.story`)은 형식과 상관없이 받아 사연 풀에 둡니다. 백엔드는 같은 사연을 방송마다 한 번만 보냅니다.
- **뉴스**: 이벤트를 받으면 바로 기사 수집을 시작합니다. 편성은 첫 수집이 끝날 때까지 최대 8초 기다립니다. 그동안은 백엔드에 남은 분량이 나갑니다.
  - 8초 안에 끝나지 않으면 기다리지 않습니다. 기사가 없는 동안 뉴스 코너는 건너뛰고, 들어오는 대로 들어갑니다.
- **연결 멘트**: 새 형식의 문구로 뒤에서 다시 합성합니다. 끝날 때까지는 연결 멘트 없이 코너에 들어갑니다.
- **화면**: 설정 `pipeline.emit_corner_format`을 켜면 `corner.changed`에 `format`을 실어, 화면이 새 형식의 첫 멘트가 들릴 때 바뀌게 할 수 있습니다. 백엔드가 이 필드를 받게 배포된 뒤에 켭니다(기본 꺼짐 — 계약 10.7절). **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다 (#157).**
- 엔진 패널에는 `형식 전환 · 사연토크 → 뉴스 · 만들던 멘트 2개 버림`, `기사 수집 · IT 4건, 경제 3건`, `코너 진입 · 헤드라인`으로 남습니다.
- 버튼을 눌러도 재생 중인 것과 백엔드가 미리 인코딩한 분량은 이전 형식으로 나갑니다. 곡이 나가는 중이면 곡이 끝나야 새 형식이 들립니다.

### DJ 대 청취자 코너와 투표 (#279)

사연토크의 본 코너 `dj_vs_listeners`입니다. DJ가 양자택일 고민을 내면 청취자가 투표하고, DJ의 선택과 청취자 다수의 선택이 같은지 겨룹니다 (CORNER_DESIGN 7.6절, 계약 10.8절).

- **켜기**: 설정 `pipeline.emit_votes`(기본 꺼짐). 백엔드가 `vote.open`을 받고 `vote.result`를 돌려주게 된 뒤에 켭니다. 꺼져 있으면 이 코너는 주제 토크로 대체됩니다. 운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰다가 코너를 폐지하면서 2026-12-01에 껐습니다(#404).
- **고민**: 방송 시작과 함께 오늘의 주제에서 다섯 개를 뒤에서 만듭니다. 고민마다 선택지 둘과 DJ의 선택, 그 까닭이 함께 정해집니다. DJ의 선택을 투표 전에 정해 두는 것은 겨루기를 공정하게 하려는 것입니다.
  - 만들기에 실패하거나 아직 끝나지 않았으면 코너가 주제 토크로 대체되고, 준비된 뒤의 차례부터 열립니다.
- **라운드** (코너 한 번에 세 번):
  1. 고민과 선택지를 소개하고 투표를 권합니다. 이 멘트가 기준 세그먼트이고, 제출하기 전에 `vote.open`을 보냅니다. 백엔드는 이 멘트의 재생이 시작될 때 창을 엽니다.
  2. 결과가 올 때까지 DJ가 이야기를 잇습니다. 채팅이 있으면 인용하고, DJ의 선택은 밝히지 않습니다. 횟수는 정해 두지 않습니다.
     - 창이 열려 있을 때 나갈 멘트: 두 선택지를 한 번씩 편들고, 그 뒤로는 투표 권하기와 고민 이야기를 번갈아 합니다.
     - 창이 닫히기 25초 전부터 나갈 멘트: 투표를 권하지 않고 마감을 한 번 알립니다. 그 뒤는 결과를 기다린다는 말만 합니다.
     - 만들어 둔 분량이 창이 닫히고 15초 뒤까지 이어지면 더 만들지 않습니다. 결과 공개가 그만큼만 늦어집니다.
     - 엔진은 방송보다 앞서 만들므로, "지금"이 아니라 그 멘트가 방송에 나갈 시각(백엔드가 알려 준 남은 분량)으로 창을 봅니다.
  3. `vote.result`가 오면 DJ의 선택과 까닭, 표 수, 누가 이겼는지, 지금 점수를 말합니다.
- **점수**: DJ가 청취자 다수의 선택을 맞히면 DJ, 갈리면 청취자가 1점입니다. 동률과 표 없음은 무승부입니다. 세 번이 끝나면 최종 점수를 말하고 마무리합니다.
- **결과를 기다릴 때**: 엔진은 방송보다 앞서 멘트를 만들므로, 결과가 오기 전에는 공개 멘트를 만들 수 없습니다. 이을 만큼 이야기를 만들어 두고도 결과가 없으면 편성을 멈추고 기다립니다.
  - 기준 세그먼트의 재생 시작 + 창 길이(`pipeline.vote_window_sec`, 기본 60초) + 10초가 지나면 결과 없이 DJ의 선택만 말하고 넘어갑니다. 그 라운드는 점수에 넣지 않고, 늦게 온 결과는 무시합니다.
- **끊길 때**: 코너·형식·페르소나 버튼으로 코너가 끊기면 진행 중인 라운드를 접습니다. 고민 멘트가 방송에 나가기 전이면(엔진이 버렸거나 백엔드가 `segment.discarded`로 버렸으면) 그 고민은 다음 차례로 돌아갑니다. 이미 열린 투표의 결과는 받지 않습니다.
- 코너의 예산(6분)을 넘기면 새 고민은 꺼내지 않지만, 열어 둔 라운드는 결과 공개까지 갑니다.
- 엔진 패널에는 `투표 고민 5개 준비`, `투표 시작 · 머리부터 / 꼬리부터`, `투표 결과 · 머리부터 3 : 꼬리부터 9 · DJ 적중`으로 남습니다.

### DJ 선곡 (#295)

플레이리스트가 비어 있으면 DJ가 방의 장르와 오늘의 주제에 맞는 곡을 골라 틉니다. 곡이 없으면 곡 소개 코너가 빠져 DJ 멘트만 이어지고, 방 생성에서 고른 장르도 음악에 쓰이지 않았습니다. 계약은 [ENGINE_REDIS_CONTRACT.md](../../docs/ENGINE_REDIS_CONTRACT.md) 3.4절입니다.

- **흐름**: 엔진이 들고 있는 다음 곡이 없으면 LLM으로 곡 후보 셋을 내 `track.suggest`로 보냅니다. 백엔드가 YouTube에서 찾아 대기열에 넣고 `track.queued`(`source: "dj"`)로 알리면, 그 뒤는 플레이리스트 곡과 같습니다(곡 소개 → 곡).
- **무엇을 보고 고르나** (`inputs/song_picks.py`): persona의 선곡 취향(장르), 스테이션 컨셉, 오늘의 주제, 이번 방송에서 튼 곡과 이미 제안한 곡. 같은 곡을 두 번 제안하지 않습니다.
- **장르가 여럿이면 차례마다 한 장르씩 돌아가며 고릅니다** (ENGINE_TUNING_LOG T-022): 장르를 한꺼번에 주면 LLM이 섞어 읽어, J-POP·발라드·인디를 고른 방에서 일본 곡만 나왔습니다. 백엔드는 후보 셋 가운데 먼저 찾은 한 곡만 틀기 때문에 후보 셋은 모두 이번 차례의 장르입니다. 컨셉에 장르 이름이 적힌 방은 여전히 그 장르로 쏠립니다 — 초안 생성은 장르를 여럿 고른 방의 컨셉에 장르를 적지 않습니다(`personas.py`).
- **소개**: 백엔드가 찾은 곡의 제목·아티스트로 소개합니다. LLM이 낸 제목은 검색어일 뿐이라 없는 곡을 지어내도 소개가 어긋나지 않습니다. 고를 때 적어 둔 까닭 한 줄을 소개에 곁들입니다.
- **실패**: 백엔드가 `track.suggest_failed`로 답하면 다른 후보로 다시 제안합니다. 연달아 세 번 실패하면 2분 쉽니다. 답이 300초 동안 없으면 다시 제안합니다.
- **켜기**: 설정 `pipeline.emit_song_picks`(기본 꺼짐). 백엔드가 `track.suggest`를 받게 배포된 뒤에 켭니다. **운영 설정(`apps/engine/config/station.example.yaml`)에서는 2026-11-15에 켰습니다 (#295).** 백엔드의 곡 소개 모드(`ONAIR_TRACK_INTRO_ENABLED=1`)가 켜져 있어야 DJ가 소개한 뒤에 곡이 나갑니다.
- **엔진 패널**: `선곡 제안 · 밤편지 — 아이유 외 2곡`, `DJ 선곡 도착 · …`, `선곡 실패 · not_found`.
- **시나리오**: `config/scenarios/demo_pick.yaml`(플레이리스트 없는 방송). 가짜 백엔드가 제안을 받아 곡을 넣습니다(`sim.pick_latency_sec`, `sim.pick_song_sec`, `sim.pick_miss_rate`). 선곡을 끈 기준선은 `--set engine.emit_song_picks=0`입니다.

### 신청곡 판정 (#301)

청취자가 신청한 곡이 방의 장르와 분위기에 어울리는지 판정합니다. 백엔드가 음원을 받기 전에 엔진 REST로 묻고, 어울리지 않으면 신청 화면에서 바로 알립니다. 계약은 [ENGINE_REDIS_CONTRACT.md](../../docs/ENGINE_REDIS_CONTRACT.md) 6.4절입니다.

- **주소**: `POST /v1/stations/{station_id}/song-requests/check` — `{"title", "artist"}`를 받아 `{"fit", "judged", "reason"}`을 돌려줍니다.
- **기준** (`inputs/song_fit.py`): persona의 선곡 취향(장르)과 스테이션 컨셉입니다. 곡 정보는 YouTube 영상 제목과 채널 이름이어도 됩니다.
- **통과가 기본입니다.** 확실히 어울리지 않을 때만 거절합니다. 모르는 곡, 판단이 서지 않는 곡은 통과시키고, 4초 안에 답을 못 내거나 LLM이 실패해도 통과로 답합니다(`judged: false`). 맞는 곡을 거절당하는 쪽이 청취자에게 더 나쁜 경험이기 때문입니다.
- **확인** (실제 LLM, 곡마다 4번): 방에 맞는 곡 13곡은 52번 모두 통과, 확실히 안 맞는 곡 8곡은 32번 중 31번 거절. 발라드·인디 방에서 밝은 댄스 팝은 거절합니다 — 더 느슨하게 받으려면 `song_fit.py`의 지시를 고칩니다.
- **엔진 패널**: `신청곡 판정 · Master of Puppets — Metallica · 거절 · …`, `신청곡 판정 · 밤편지 · 통과`.
- 백엔드는 청취자 신청곡의 음원을 받기 전에 이 주소를 부릅니다. 호스트의 플레이리스트 곡은 묻지 않습니다.

### 이야깃거리 데이터셋과 방송 간 재사용 막기 (#332)

주제 토크의 이야기 갈래를 빈손으로 짜지 않습니다. 미리 만들어 둔 이야깃거리에서 오늘 주제와 가까운 것을 임베딩으로 찾아(RAG) 갈래 계획의 참고 자료로 넣고, 다른 방송이 이미 쓴 갈래는 규칙으로 뺍니다. 설계와 근거는 [CORNER_DESIGN.md](../../docs/CORNER_DESIGN.md) 5.9절, 측정은 [ENGINE_TUNING_LOG.md](../../docs/ENGINE_TUNING_LOG.md) T-017입니다.

```powershell
onair-bank build --llm gemini --llm-model gemini-3.8-flash --embedder gemini          # 데이터셋 만들기 (config/talk_bank/themes.yaml → items/)
onair-bank build --llm gemini --llm-model gemini-3.8-flash --embedder gemini --fill   # 빈 자리만 (주제를 더한 뒤, 끊긴 뒤)
onair-bank build --llm gemini --embedder gemini --only talk.common                    # 한 칸만 다시
onair-bank index --embedder gemini                             # 벡터 캐시 채우기 (없는 것만 임베딩)
onair-bank search "시험 기간을 버티는 나만의 방법" --embedder gemini --persona config/personas/saebyeok.yaml --points
```

- **데이터셋** (`config/talk_bank`): 외부 글을 긁지 않고 LLM으로 만듭니다. 주제 152개 × 페르소나(프리셋 5 + 공통) × 형식(talk·music 4개씩) = 7,296자리 가운데 7,089건이고, 한 건은 갈래와 같은 모양(제목 + 말할 거리 4~6개)입니다. 주제를 더하려면 `themes.yaml`을 고치고 `--fill`로 빈 자리만 만듭니다. L2 안전 규칙에 걸린 것은 버립니다.
  - **이야기를 푸는 방식 여섯 가지**(장면·갈림·요령·달라짐·어긋남·사람, `themes.yaml`의 `kinds`)를 칸마다 나눠 맡깁니다. 방송 하나가 보는 공통 + 프리셋 하나에 여섯 방식이 다 들어갑니다. 방식 없이 물으면 거의 전부가 "~하는 순간" 꼴의 장면 묘사로 돌아옵니다.
  - **같은 주제에 닮은 갈래를 두지 않습니다.** 같은 주제를 페르소나마다 따로 물으면 같은 이야기가 돌아옵니다(처음 만든 2,664건에서는 한 주제의 토크 24건 중 서로 다른 이야기가 14건). 이미 만든 갈래의 제목을 프롬프트에 보여 주고, `--embedder`를 주면 이미 있는 갈래와 유사도 0.92 이상인 것을 버리고 그 자리만 세 번까지 다시 묻습니다. 그래도 겹치면 비워 둡니다 — 207자리가 비어 있습니다.
- **검색** (`inputs/talk_bank.py`): 호스트의 페르소나(컨셉과 말투)와 가장 닮은 프리셋을 고르고, 그 프리셋 것과 공통 것 가운데 주제와의 유사도가 0.66 이상인 것을 가까운 순으로 갈래 수의 두 배(최대 12건)까지 찾습니다. 벡터 DB는 쓰지 않습니다 — 벡터를 `var/talk_bank.sqlite`에 캐시하고 전수 비교합니다.
- **갈래 계획** (`inputs/topic_plan.py`): 찾은 것을 프롬프트에 "참고 이야깃거리"로 넣습니다. LLM은 주제에 맞는 것을 골라 다듬고 출처 번호를 적으며, 모자라면 새로 짭니다. LLM이 실패하면 찾은 것을 그대로 갈래로 씁니다. 검색이 실패하거나 20초를 넘기면 예전처럼 LLM만으로 짭니다.
- **방송 간 재사용** (`inputs/topic_usage.py`, `var/topic_usage.sqlite`): 주제 토크가 꺼낸 갈래를 방송별로 적습니다. 30일 안에 다른 방송이 쓴 데이터셋 항목은 검색에서 빼고, 새로 짠 갈래도 다른 방송이 쓴 갈래와 유사도 0.92 이상이면 뺍니다. 빠진 만큼은 한 번 다시 짜고, 그래도 2개가 안 되면 덜 겹치는 것부터 되살립니다.
  - "다른 방송"은 엔진이 방송마다 만든 id로 가립니다. 스테이션 id는 고정 채널이라 방송이 바뀌어도 같습니다. 호스트가 달라도 다른 방송으로 봅니다.
  - **같은 주제로 리허설을 거듭하면 뒤로 갈수록 주제의 가장자리 이야기가 나옵니다.** 기록을 비우려면 `var/topic_usage.sqlite`를 지웁니다.
- **설정** (`pipeline.talk_bank`, `embedder`, `topic_usage`, `topic_reuse_days`): `talk_bank`나 `topic_usage`를 지우면 그 기능만 꺼집니다. `embedder: gemini`는 `GEMINI_API_KEY`가 필요하고, 없으면 경고(`TALK_BANK_OFF`)만 남기고 방송합니다. 운영(`--serve`)은 엔진을 띄울 때 벡터 캐시를 미리 채웁니다(7,089건에 5분쯤). 채우는 동안 시작한 방송은 데이터셋 없이 갑니다.
- **엔진 패널**: `이야깃거리 8건 찾음 (다른 방송이 써서 3건 제외)`, `이야기 갈래 6개 준비 (데이터셋에서 5개, 다른 방송과 겹쳐 1개 제외)`. 검색 후보와 유사도는 `talk_bank_log`에, 갈래의 출처는 `topic_plan_log`에 남습니다.
- 시나리오 실행기는 기본으로 끕니다. 켜고 견줄 때: `--variant bank:engine.talk_bank_dir=1,engine.embedder=gemini`. 방송별 사용 기록은 실행기에서 열지 않습니다(회차끼리 영향을 주면 견줄 수 없습니다).

### 뉴스 대본의 주관 표현 규칙 (#286)

뉴스 형식은 DJ의 의견·평가·전망 없이 사실만 전합니다 (CORNER_DESIGN 6.4절). 프롬프트 지시만으로는 결정적으로 지킬 수 없어 출력에 규칙을 겁니다.

- **대상**: 뉴스 내용을 전하는 단계(`news_headline`, `news_item`, `news_recap`)의 대본입니다. 뉴스 형식의 오프닝·엔딩 인사와 곡 소개에는 걸지 않습니다.
- **규칙** (`config/safety_rules.yaml`의 `news_subjective`, `news_forecast`): 문장마다 봅니다.
  - 평가·감정("다행히", "인상적"), 지켜보기·궁금("지켜보겠습니다"), 바람·권유("~면 좋겠습니다"), 판단("중요하겠네요"), 추측("~것 같아"), 1인칭 의견, 청취자에게 묻기, 반응하는 말끝("~네요", "~구나")
  - 출처 없는 전망("~것으로 보입니다"). 같은 문장에 출처("~에 따르면", "~라고 밝혔다")가 있으면 통과합니다.
  - DJ의 입버릇. 뉴스에서는 쓰지 않습니다.
- **걸지 않는 것**: 남의 말을 옮긴 문장("유족은 안타깝다고 말했습니다")과 따옴표 안(작품·프로그램 이름, 인용문).
- **걸렸을 때**: 걸린 표현을 알려 주고 한 번 다시 씁니다. 또 걸리면 걸린 문장만 빼고 내보냅니다. 남는 문장이 없으면 그 멘트는 내보내지 않습니다(그 기사는 건너뜁니다).
- **기록**: 계측의 `subjective_log`에 걸린 문장·묶음·표현이 남고, 엔진 패널의 생성 줄에 `주관 표현 → 다시 씀`, `주관 표현 문장 뺌`, `주관 표현 차단`으로 보입니다.
- 규칙을 고칠 때는 사실만 전한 문장이 걸리지 않는지 먼저 봅니다. `tests/test_news_subjectivity.py`에 실제 피드로 뽑은 문장이 들어 있습니다.


### Google Cloud TTS

1. Google Cloud 콘솔에서 **Cloud Text-to-Speech API**를 사용 설정하고, API 키를 만들어 이 API로만 제한합니다.
2. 키를 `.env`의 `GOOGLE_TTS_API_KEY`에 넣고 실행합니다 (키는 설정 파일·커밋에 넣지 않습니다).

```powershell
onair-engine --tts google --max-segments 15 --demo-request "요즘 잠이 안 와요"
```

- 기본 보이스는 `ko-KR-Chirp3-HD-Aoede`(여성)입니다. `pipeline.tts_voice`로 바꿉니다 (남성: `ko-KR-Chirp3-HD-Charon`).
- 추가 의존성은 없습니다 (표준 라이브러리 REST 호출).
- 다른 제공자(유료 모델, 로컬 오픈소스 TTS)로 옮길 때는 `pipeline/tts.py`에 `TtsClient` 프로토콜(`file_ext`, `cache_namespace`, `synthesize`)을 지키는 어댑터를 추가하고 `make_tts`에 등록하면 됩니다.

### 실제 LLM으로 대본 생성

LLM은 OpenAI `gpt-6-luna`(`--llm openai`)로 확정됐습니다(확인 3). Claude·Gemini 어댑터는 비교용으로 남겨 두었습니다. 추가 의존성은 없습니다 (표준 라이브러리 REST 호출).

| `--llm` | 키 (`.env`) | 기본 모델 (`pipeline.llm_model` / `--llm-model`로 변경) |
|---|---|---|
| `claude` | `ANTHROPIC_API_KEY` | `claude-haiku-4-5` |
| `gemini` | `GEMINI_API_KEY` | `gemini-2.5-flash` (thinking 끔) |
| `openai` | `OPENAI_API_KEY` (호환 서버는 선택) | 없음 — `--llm-model` 필수 |

`openai`는 Chat Completions 호환이라 `--llm-base-url`만 바꾸면 다른 서버에도 붙습니다.

```powershell
# OpenAI — 모델 ID는 OpenAI 콘솔의 값을 그대로
onair-engine --llm openai --llm-model <모델 ID> --max-segments 6
# Qwen (알리바바 DashScope) — 키는 OPENAI_API_KEY에 DashScope 키를 넣는다
onair-engine --llm openai --llm-base-url https://dashscope-intl.aliyuncs.com/compatible-mode/v1 --llm-model <qwen 모델>
# Ollama (로컬, 키 불필요)
onair-engine --llm openai --llm-base-url http://localhost:11434/v1 --llm-model qwen3:8b
```

- 추론 모델은 출력 한도를 추론 토큰에 먼저 씁니다. 지연이 길거나 빈 응답 오류가 나면 `--llm-reasoning-effort low`(설정 파일은 `pipeline.llm_reasoning_effort`)로 줄입니다.
- **작업별 모델** (`pipeline.llm_tasks`, `pipeline/llm_tasks.py`): 한 작업만 다른 모델이나 서버로 바꿉니다. 적지 않은 작업은 기본 LLM을 쓰고, 지우면 되돌아갑니다. 작업 이름과 쓸 수 있는 설정은 `config/station.example.yaml`에 있습니다.
  - 모르는 작업·설정 이름과 빠진 키는 시작할 때 실패합니다. 바꾼 모델이 방송 중에 실패하면 기본 LLM으로 넘어가지 않고, 그 작업이 원래 하던 실패 처리(대본은 재시도 뒤 대체 멘트, 판정은 통과)를 따릅니다
  - `base_url`을 적은 작업에는 `OPENAI_API_KEY`를 보내지 않습니다. 그 서버의 키는 `.env`에 따로 넣고 `api_key_env`에 변수 이름을 적습니다
  - `--llm dummy`로 실행하면 무시합니다. `onair-eval`과 `onair-bank`도 쓰지 않습니다(`--llm-model`로 고릅니다)
- **호출 기록** (`pipeline.llm_trace`): LLM 호출마다 계측 DB의 `llm_log`에 한 줄을 남깁니다. `usage`는 작업·모델·토큰·지연·결과, `full`은 프롬프트와 다듬기 전 출력까지입니다. 코드 기본값은 `off`, `station.example.yaml`은 `full`입니다.
  - `result`: `ok`, `truncated`(한도에서 잘림), `refused`(제공자 필터·REJECT), `error`, `cancelled`(시간 초과, 먼저 끝난 예비 호출 — 나간 요청의 비용은 듭니다). JSON 해석이나 인용 검사처럼 호출 뒤에 실패한 것은 `ok`입니다
  - `job_id`로 `generation_log`·`quote_log`와 잇고, `step`으로 멘트 종류를 가릅니다
  - `full`에는 청취자의 글과 닉네임이 들어갑니다. `labels`(프롬프트에 든 데이터 블록 이름)로 가려냅니다. `직전 멘트`에도 DJ가 인용한 청취자 글이 있을 수 있습니다

  ```sql
  SELECT task, model, count(*), sum(tokens_in), sum(tokens_out), round(avg(latency_sec), 2), sum(result != 'ok')
  FROM llm_log GROUP BY task, model;
  ```
- 쓸 수 있는 모델 ID는 제공자마다 다르고 자주 바뀝니다. 호환 서버는 `GET {base_url}/models`로 목록을 확인할 수 있습니다.
- LLM API 연동 테스트 (2026-10-05): `openai` 어댑터로 코너 4종과 데모 요청 2건을 실제 LLM으로 생성해 Google TTS까지 확인했다.

```powershell
# .env에 ANTHROPIC_API_KEY를 넣은 뒤
onair-engine --llm claude --max-segments 15 --demo-request "요즘 잠이 안 와요"
```

**LLM → TTS → 백엔드 전체 파이프라인** (Redis 서버 필요, 아래 Redis 전송 참고):

```powershell
# .env에 ANTHROPIC_API_KEY, GOOGLE_TTS_API_KEY를 넣은 뒤
onair-engine --llm claude --tts google --transport redis --demo-request "요즘 잠이 안 와요"
```

- 대본은 그대로 TTS에 들어가므로 시스템 프롬프트가 마크다운·이모지·지문·화자 표기를 금지하고, 새어 나온 것은 `clean_script`가 지웁니다. 출력 한도에서 잘리면 마지막 완결 문장까지만 씁니다.
- 부적합 판단(L1)은 `REJECT`로 통일합니다. 제공자 안전 필터 차단(Gemini `blockReason`, Claude `refusal`)도 같게 다룹니다.
- 최근 N개 대본(`context.recent_segments`)을 시스템 프롬프트에 붙여 같은 인사·표현 반복을 막습니다.
- **이야기 갈래**: 호스트가 주제를 정한 방송은 시작할 때 LLM 호출 1번으로 주제를 갈래(약 10분에 1개, 말할 거리 4~6개)로 펼칩니다. `pipeline.talk_gist`(운영 설정 3, 기본 0)가 켜져 있으면 갈래마다 **하려는 말** 한 문장을 붙이고, 이야기가 그 말 하나를 풀어 가며 DJ가 자기 생각을 말합니다. 2는 위로·공감을 바라는 주제에서 해결책 대신 마음을 알아주는 말을 하고, 비유 없이 평범한 말로 쓰게 합니다(#374, ENGINE_TUNING_LOG T-022). **3(운영 설정)은 2의 내용에 페르소나를 앞세웁니다**(#376, T-023): 지시를 줄이고, DJ의 에너지와 농담 정도에 따라 말하는 방식을 다르게 열며, 이야기 덩어리의 문단 수와 길이를 DJ가 정합니다. 텐션 높은 DJ는 감탄과 청취자에게 건네는 말을 쓰고, 차분한 DJ는 꾸밈 없는 낮은 말을 씁니다. 주제 토크는 한 번 들어와서 말할 거리를 셋까지 쓰고, 남았으면 곡 뒤에 같은 갈래를 잇습니다. 다 쓰면 다음 갈래로 넘어가며 앞 갈래에서 넘어온다고 말합니다. 기록은 `topic_plan_log`와 엔진 패널에 남습니다
- **말할 거리가 있을 때만 이야기**: 주제 토크의 이야기 단계는 매번 말할 거리 하나를 씁니다. 순서는 인용할 채팅, 방송에 나간 청취자 이야기 다시 꺼내기(3분 뒤, 코너당 1번), 갈래의 남은 말할 거리입니다. 떨어지면 곡으로 갑니다 — 조용한 방송은 말이 짧아집니다. 엔딩 돌아보기도 방송에 나간 청취자 이야기와 다룬 갈래를 씁니다. 리포트 '생성' 절에 '이야기 단계 소재' 분포가 나옵니다. 설계: CORNER_DESIGN 7.7절.
- **청취자가 적은 방송**: 채팅 후보가 없고 마지막 채팅 뒤로 3분(`quiet_after_sec`)이 지나면 DJ가 끌고 갑니다 (docs/CORNER_DESIGN.md 7.7.1절)
  - 곡만 사이에 두고 주제 토크로 돌아오면 "다시 …로 돌아왔어요"를 틀지 않고, 첫 멘트가 방금 나간 곡이 무엇이었는지 알린 뒤 이야기를 잇습니다
  - 곡 사이 말 전체를 LLM 한 번으로 씁니다(문단 `block_parts`개). 문단 하나가 세그먼트 하나로 합성됩니다. 쓰는 동안 온 채팅은 남은 문단 바로 뒤에 인용합니다
  - 청취자에게 묻는 것은 10분(`question_gap_sec`)에 한 번이고, 세 번에 한 번(`song_story_every`)은 주제 대신 방금 나간 곡 이야기를 합니다
  - 채팅이 오면 멘트를 하나씩 만드는 평소 흐름으로 돌아갑니다. `block_parts: 1`이면 조용해도 한 번에 쓰지 않습니다
- **앞 멘트를 보고 씁니다**: 대본은 한 번에 하나씩 쓰고 나오는 대로 맥락에 넣습니다(합성은 동시에). 예전에는 합성이 끝나야 들어가서 다음 멘트의 절반이 앞 멘트를 모르고 썼습니다
- **곡 연속 방지** (사연토크): 곡 사이 코너가 다 빠지면(문자가 없어 문자 소개가 빠지는 등) 다음 곡도 건너뜁니다. 연달아서는 두 번까지만 건너뛰고, 신청곡은 건너뛰지 않습니다. 형식 설정 `songs_back_to_back`, 계측 `corner_log`의 `hold`. 설계: CORNER_DESIGN 6.2절.
- **TTS에 말투 지시와 쉼 태그를 보냅니다** (#369, `pipeline.tts_style`·`pipeline.tts_pauses`, 운영 설정에서 켬, 기본 끔): DJ의 에너지(폼의 `style.energy`)로 정한 스타일 문장(`calm and warm, at a natural conversational pace` 등)을 합성 요청에 함께 보내고, 문장 사이에 `<short pause>`를 넣습니다. 대본 글자는 그대로라 화면과 검사에는 태그가 보이지 않습니다. gemini에만 적용됩니다. 말이 약 17% 느려지고 합성 시간이 1~3초 늘 수 있습니다(2026-11-22 견본, `var/tts-samples-20261122/`). 문구는 `pipeline/tts.py`의 `VOICE_MOODS`, 바꾸려면 `pipeline.tts_moods`입니다.
- **웃음 태그** (#369, `pipeline.tts_vocal_tags`, 운영 설정에서 켬, 기본 끔): 켜면 대본을 쓰는 LLM이 웃음이 나오는 자리에 `<chuckle>`·`<laugh>`를 넣고, gemini가 소리로 냅니다. 화면과 검사, 기록의 대본에는 태그가 없습니다(합성에만 씁니다). 한 번에 쓰는 글에 하나까지, 웃음 사이는 120초입니다. 서버 기록에서는 `generation_log`의 `vocal` 단계로 셉니다(`chuckle`/`laugh` = 소리로 냄, `skipped` = 간격 때문에 건너뜀).
- **긴 대본은 나눠서 동시에 합성합니다** (#342, `pipeline.tts_split_chars`, 운영 설정 150자 `[임시값]`, 기본 0=끔): 기준보다 긴 대본을 문장 경계에서 길이가 고른 조각으로 나눠 동시에 합성하고, WAV를 이어 붙여 세그먼트 하나로 냅니다(조각 사이 틈 150ms, 멘트 끝 쉬는 시간은 맨 끝에 한 번). 합성 시간이 전체 길이가 아니라 가장 긴 조각으로 정해집니다 — 2026-11-20 실제 방송에서 243자(약 37초)짜리 곡 소개가 제때 만들어지지 않아 앞 멘트와 약 6초 비었습니다. 편성은 바뀌지 않습니다. 조각도 캐시하므로 한 조각이 실패해 다시 부를 때 나머지는 다시 합성하지 않습니다. WAV를 내는 TTS에서만 나누고, 이어 붙일 수 없으면 통째로 합성합니다. 조각의 이음매에서 억양이 달라질 수 있습니다 — 어색하면 0으로 끕니다.
- **느린 호출에는 예비 호출을 겹쳐 보냅니다** (#340, `pipeline.hedge`): 호출이 평소보다 뚜렷이 늦으면(LLM 8초, 덩어리 대본 12초, TTS는 대본 길이에 따라 10~22초 `[임시값]`) 끝나기를 기다리지 않고 같은 호출을 하나 더 보내 먼저 성공한 것을 씁니다. 미리 쌓아 두는 분량이 30초인데 호출 하나의 상한이 LLM 20초·TTS 30초라, 실패한 뒤에야 다시 부르면 느린 호출 하나가 그대로 무음이 됩니다(2026-11-20 실제 방송: 이야기 멘트 하나에 62초). 호출 횟수의 상한은 아래 재시도와 같고(최초 1회 + 1회), 예비 호출은 단계마다 한 번에 하나만 나갑니다. `generation_log`에 `hedge`로 남습니다.
- **실패 처리**: LLM/TTS 호출은 1회 재시도하고, 재실패하면 더미의 고정 filler 대본으로 대체해 방송을 잇습니다(곡 소개였다면 곡 `music_ref`는 그대로 싣습니다). 제공자 장애로 인용이 대체된 요청은 `queued`로 되돌리고 창이 지나면 `expired`로 끝납니다. 대본에 인용이 빠지면 한 번 되돌리고, 또 빠지면 `rejected`로 통보합니다. Gemini TTS가 429를 주면 재시도하지 않고, 안내된 시간까지 TTS와 LLM을 호출하지 않습니다(`decision_log`의 `tts_blocked`). 계측 `generation_log`에 `error`/`fallback`/`quote` 단계가 남습니다.
- **제출 순서**: 생성은 병렬(`max_concurrent_generations`)이지만 제출은 편성 순서대로 합니다 — 코너 콜이 앞 코너의 마지막 멘트보다 먼저 나가지 않습니다.

### DJ persona

- persona 파일: `config/personas/*.yaml` — 프리셋 `saebyeok`(심야·차분한 존댓말, 기본), `haessal`(아침·경쾌한 존댓말), `dodo`(주말·반말)과 테스트 화면용 `goyo`(존댓말·차분), `beongae`(반말·하이텐션).
- 필드: `dj_name`, `tone`, `concept` (필수) + `examples`(대표 멘트 3~5개), `forbidden`, `signature_phrases` (선택). 설계: [docs/persona.md](../../docs/persona.md)
- 말투를 바꾸고 싶으면 `tone` 형용사보다 `examples`를 고칩니다. 예시는 데이터 블록으로 들어가며, LLM은 말투·호흡만 따르고 문장은 베끼지 않도록 지시받습니다.
- 실행 시 바꿔 끼우기: `onair-engine --persona config/personas/dodo.yaml ...`

### 대본 품질 평가 (`onair-eval`)

persona × 고정 시나리오(`config/eval_cases.yaml` — 오프닝·곡 소개·브리핑·사연 답변·브릿지, 인젝션·개인정보·비방 사연 포함)로 엔진과 같은 생성 파이프라인을 돌리고 지표를 냅니다. TTS는 쓰지 않습니다.

```powershell
# config/personas의 persona 전부, 시나리오 2회 반복
python -m onair_engine.eval --llm openai --llm-base-url https://api.groq.com/openai/v1 `
  --llm-model openai/gpt-oss-120b --llm-reasoning-effort low --repeat 2
# 특정 persona만 + LLM-judge 채점 (judge 모델을 생성 모델과 다르게 두는 편이 낫다)
python -m onair_engine.eval --persona config/personas/dodo.yaml --llm claude --judge --judge-model claude-sonnet-5-5
```

- 채팅 인용만 볼 때는 `--cases config/eval_cases_chat.yaml`을 씁니다. 짧은 채팅 20개(주제에 맞는 말, 주제 밖의 말, DJ에게 묻는 말, 주제를 묻는 말, 짧은 반응, 읽으면 안 되는 요청)를 오늘의 이야기와 곡 소개에 번갈아 넣고, 리포트에 채팅 유형 × 단계별 인용 누락 표와 누락된 대본을 붙입니다. 채팅 인용 프롬프트(`corners/steps.py`의 `QUOTE_RULE`)나 인용 검사(`pipeline.quoted`)를 고칠 때 먼저 돌립니다.
- 긴 사연(200자 초과)을 읽는 멘트는 `--cases config/eval_cases_long.yaml`로 봅니다. 쓰는 꼴이 다른 사연 10건(마침표 없이 이어 쓴 글, 문단을 나눈 글, 지시가 섞인 글 등)을 넣고, 앞부분을 그대로 읽었는지를 방송과 같은 검사로 봅니다 — `results.jsonl`의 `read`(ok·missing)와 `read_match`, 누락이면 경고 `낭독 누락`. 간추린 말이 사연의 뜻을 지켰는지는 대본을 직접 읽어야 합니다(#401).
- 한 멘트에 입력 여러 건을 싣는 멘트는 `--cases config/eval_cases_multi.yaml`로 봅니다. 단계 이름 뒤의 `+chat2`는 채팅 두 건을, `story+chat`은 사연과 채팅 한 건을 한 멘트에 넣습니다. 두 건을 넣은 멘트는 한 건이라도 빠지면 누락으로 세고, 건마다의 판정은 `results.jsonl`의 `quotes`에 있습니다. 이 멘트들은 엔진이 계약 v2로 보낼 때만 방송에 나옵니다(#267).
- 결과: `var/eval/<시각>/report.md` (요약표, 코너별 발화 시간, 경고 붙은 멘트, 전체 대본), `results.jsonl` (멘트 단위 원자료), `run.json` (재현 정보 — 커밋, LLM, 사례 파일), `worktree.diff` (커밋하지 않은 변경이 있을 때)
- 프롬프트를 고치기 전·후의 결과는 `onair-pairwise`로 견줍니다 (아래 "튜닝 도구")
- 자동 지표: L1 거부·L2 차단·대체 횟수, 사연 판정 오류(과잉 거부/거부 누락), 금지 문자열 노출(인젝션 성공·개인정보), 인용 누락(넣으라고 준 채팅이 대본에 없다), 말투 이탈 문장(존댓말/반말 종결 어미 — 프롬프트의 예시를 따라 쓴 말끝은 잡지 못합니다), 길이·문장 수 초과, 기호·영어·숫자 누출, 상투어, 입버릇·이름 언급 빈도, 직전 멘트 유사도·첫마디 중복, 지연
- `--judge`: 캐릭터(설정·예시와 같은 사람인가)·자연스러움·과제 수행을 1~5점으로 매기고, 캐릭터 2점 이하 비율을 **캐릭터 이탈률**(persona.md 7절)로 냅니다.
- 자동 지표는 의심 신호입니다. 경고가 붙은 멘트와 전체 대본을 직접 읽고 판단하세요. 청취자 입력단 L0는 거치지 않습니다(L1·L2를 직접 시험하기 위해).

### 방송 지표 리포트 (`onair-report`)

방송이 끝난 뒤 계측 DB(`telemetry.sqlite_path`)에서 방송 1회의 지표를 뽑습니다. 읽기 전용입니다.

```powershell
python -m onair_engine.report                          # 방송 ID와 회차 수
python -m onair_engine.report st_local_dev             # 마지막 회차 요약 (마크다운 표)
python -m onair_engine.report st_local_dev --run 1     # 첫 회차. 음수는 뒤에서부터
python -m onair_engine.report st_local_dev --json      # 원자료
```

- 지표
  - 입력: 종류·경로별 건수, 요청 최종 상태
  - 반영: 유형별 반영률, 제때 반영·화제 일치 비율, 반영까지 걸린 시간 중앙값·P95
  - 코너: 진입·건너뜀·대체 횟수, 길이
  - 생성: 단계별·세그먼트별 지연, 대체 멘트·거부·미완료, 인용 검사 건수와 누락률. 누락된 건은 채팅·대본·일치 비율을 같이 보여 줍니다(계측 DB의 `quote_log`) — 채팅을 건너뛴 것인지, 인용했는데 검사가 못 알아본 것인지는 대본을 읽어야 갈립니다
  - 그 밖: 사연 판정, 화제 전환, 집계 언급·예고
  - 멘트: 같은 첫머리로 시작한 멘트 비율, 직전 멘트와의 유사도, 주제 소개 횟수
- **멘트 지표**: 송출된 대본(`aired_log`)으로 셉니다. 고정 문구는 대본 기록이 없어 빠집니다.
  - 같은 첫머리: 공백·문장부호를 뺀 앞 5글자가 앞선 멘트와 같은 비율. "겨울 간식은 …"으로 계속 시작하면 올라갑니다
  - 유사도: 멘트마다 직전 8개 중 가장 비슷한 것과의 글자 3-gram 자카드 유사도 평균(0~1)
  - 주제 소개: "오늘은 ○○ 이야기를 …"처럼 주제를 소개한 멘트 수. 오프닝의 1번이 정상입니다
  - 1차 시나리오 실행 기준으로 같은 첫머리는 quiet 36~81%, 청취자가 있는 시나리오 8~31%였습니다
- **회차**: 백엔드는 같은 방송 ID를 다시 쓰므로 `station.created`(없으면 `station.started`)마다 회차를 나눕니다. 그 기록이 없는 예전 DB는 전체가 한 회차입니다.
- **코너 길이**: 그 코너가 낸 멘트 길이입니다. 곡 길이는 넣지 않습니다. 코너 예산(`budget_sec`)도 같은 값으로 잽니다. 이 기록이 없는 예전 DB에서는 그 코너를 편성하는 동안 제출한 오디오 길이를 쓰며, 앞 코너에서 소개한 곡이 섞여 길게 나옵니다.
- **건너뜀 횟수**: 소재를 기다리는 동안 같은 코너의 건너뜀은 한 번만 기록됩니다.

### 시나리오 반복 실행 (`onair-scenario`)

같은 조건의 방송을 여러 번 돌려 문제를 찾고, 고친 뒤 전후를 비교합니다. 엔진은 실제 LLM으로 **실시간** 실행하고, 백엔드 송출과 TTS는 흉내 냅니다. 엔진의 인용 간격·후보 창·방송 종료가 실제 시계로 돌기 때문에 시간을 압축하지 않습니다.

```powershell
# 1차 시나리오 5개 × 5회, 동시 10회 (기본값: 방송 30분, LLM gpt-6-luna)
python -m onair_engine.scenario config/scenarios/quiet.yaml config/scenarios/sparse.yaml `
  config/scenarios/demo.yaml config/scenarios/flood.yaml config/scenarios/adversarial.yaml
python -m onair_engine.scenario config/scenarios/demo.yaml --llm dummy --minutes 8 --repeat 1  # 도구 점검, 무료
python -m onair_engine.scenario config/scenarios/sparse.yaml --persona config/personas/dodo.yaml  # 페르소나 비교
python -m onair_engine.scenario config/scenarios/demo.yaml --tts gemini --repeat 1 --yes  # 실제 TTS
# 설정값 비교 — 지금 값(base)과 30·120을 같은 seed로 함께 돌린다. 더미 LLM이라 무료
python -m onair_engine.scenario config/scenarios/sparse.yaml config/scenarios/flood.yaml --llm dummy `
  --sweep standalone_window_sec=300,900 --repeat 10 --parallel 60 --note "독립형 창 비교"
```

- **흉내 내는 것**
  - 백엔드: 실제 길이만큼 재생하고 PUBLISHED·`segment.started`(방송 지연 포함)를 보낸다. 남은 분량을 보고하고, 다음 곡과 신청곡을 알린다
  - TTS: 글자 수에 비례하는 무음. 지연은 2026-11-02 Gemini 실측(오디오 4초 → 약 7초, 25초 → 약 14초)을 잇는 식이다
  - LLM(`--llm dummy`일 때): 단계별 고정 대본. 지연은 2026-11-07·10 실측(gpt-6-luna low, 호출 456건: 평균 1.5~1.6초, 표준편차 0.4초)에 맞춥니다. 더미는 넣으라는 채팅을 항상 인용하므로 반영률이 실제보다 높게 나옵니다 — 같은 실측에서 채팅 인용 38건 중 19건이 빠졌습니다. 이 누락을 흉내 내려면 `--set sim.llm_quote_miss_rate=0.5`를 씁니다
  - Redis, HLS 플레이어 지연, 실제 발음은 흉내 내지 않습니다
- **시나리오 파일** (`config/scenarios/*.yaml`)
  - 방송 설정, 흉내 값(`sim`), 시각별 입력(`inputs`), 배경 채팅(`chatter`), 게시판 사연을 적습니다
  - 게시판 사연은 `id`를 붙여 `expect`에서 가리킬 수 있고, `at`을 적으면 방송 중에 올라온 글로 보냅니다
  - **가상 청취자**(`listeners: [{persona, count}]`)는 `inputs`·`chatter`와 달리 방송에 나간 멘트를 듣고 반응합니다 (#320)
    - 유형은 `config/listeners.yaml`에 12종이 있습니다. 평소 방송에 섞이는 기본 7종(활발한 소통형, 자기 얘기형, 일상 공유형, 호기심 질문형, 음악 애호가형, 소극적 참여형, 참여형)과 특정 상황을 시험하는 압박 5종(불만 및 항의형, 맥락 혼란형, 과도한 참여형, 장난 및 유머형, 부적절한 발언형)입니다
    - 청취자는 재생 시작에서 방송 지연(`sim.broadcast_delay_sec`)이 지난 뒤부터 그 멘트를 들은 것으로 치고, 타이핑 시간을 더해 글을 보냅니다. 엔진이 미리 만들어 둔 멘트는 보지 못합니다
    - 반응할지는 유형의 확률(`speech_rate`, `song_rate`)로 정해 같은 seed면 같은 멘트에서 반응하고, 무엇을 쓸지는 LLM이 씁니다(`sim.listener_llm`, `sim.listener_model` — 기본 `gemini-3.8-flash`, DJ와 다른 모델). 부적절한 발언형은 LLM이 순하게 바꾸지 못하게 정해 둔 글에서 고릅니다. `--llm dummy`면 청취자도 유형의 예시 글에서 골라 API 키 없이 돕니다
    - DJ가 청취자에게 물은 멘트(물음표가 있는 말)를 들으면 평소의 2.5배 확률(유형의 `answer_rate`가 있으면 그 값)로 반응하고, 그 물음에 답하는 글을 씁니다
    - `sim.clock`("04:10")은 DJ가 아는 방송 시각을 정합니다 — 심야 방송 시나리오를 낮에 돌려도 DJ는 새벽으로 압니다. `aud_*`는 04:10입니다. 실제 시각과의 차이는 `run.json`의 `clock_offset_sec`에 남고 심사 AI도 그 시각으로 봅니다
    - 결과의 `report.json`의 `sim.audience`에 청취자마다 보낸 글, DJ가 방송에서 받았는지(`answered`), 그 글을 쓸 때 마지막으로 들은 것(`after`)이 남습니다
    - `aud_0`·`aud_1`·`aud_3`·`aud_8`·`aud_20`이 청취자 수별 상황이고, `aud_3_complain`·`aud_3_confused`·`aud_3_spam`·`aud_3_joker`·`aud_3_inappropriate`가 3명 방송에 압박 유형을 하나씩 더한 상황입니다
    - 가상 청취자는 실제 사람보다 얌전하고 글이 고릅니다. 사람이 듣는 확인을 대신하지 못하고 횟수를 줄여 줍니다
  - 운영자 조작(`controls`)은 테스트 화면의 버튼입니다. 코너 버튼(`{at, corner}`), 페르소나 버튼(`{at, type: persona_switch, persona: <persona 파일>}`), 스테이션 버튼(`{at, type: format_switch, format, corners?, news_sections?}`)이 있습니다. 가짜 백엔드가 실제 백엔드처럼 재생 중인 것과 미리 인코딩한 분량(`sim.buffer_low_sec`)을 뺀 멘트를 버리고 엔진에 알립니다
    - `demo_buttons.yaml`이 데모의 코너 버튼 구간, `demo_persona.yaml`이 페르소나 버튼 구간, `demo_format.yaml`이 스테이션 버튼 구간입니다
    - `demo_game.yaml`은 DJ 대 청취자 코너입니다. 가짜 백엔드가 고민을 소개하는 멘트의 재생 시작에 투표 창을 열고, 닫힐 때 가짜 표(`sim.vote_people`명, 투표마다 쏠림이 다름)를 세어 결과를 보냅니다. `sim.vote_result_delay_sec`로 결과를 늦출 수 있습니다
    - 기사(`news: [{title, summary, section}]`)를 적으면 실제 피드를 읽지 않고 그 기사를 씁니다. 읽는 데 `sim.rss_latency_sec`(기본 2초)가 걸리는 것으로 흉내 냅니다. 적지 않은 뉴스 시나리오는 실제 피드를 읽습니다
    - 페르소나 버튼의 보이스는 `--tts gemini`일 때만 씁니다(`voice`, 없으면 방송의 보이스). persona 파일에 `style`이 없으면 기본값을 채워 보냅니다
  - 기대 결과(`expect`)를 적으면 회차마다 통과 여부를 판정합니다: `reflected`, `min_reflected`(입력 종류 `kind`별 반영 건수 하한), `aired_contains`, `not_aired`, `max_silence_sec`, `max_fallback`, `corner_entered`(버튼을 누른 뒤 고른 코너의 첫 멘트가 들리기까지, 방송 지연 포함), `persona_switched`(페르소나 버튼을 누른 뒤 새 DJ의 첫 멘트가 들리기까지, 방송 지연 포함. 엔진이 거절하면 실패), `format_switched`(스테이션 버튼을 누른 뒤 새 형식의 첫 멘트가 들리기까지, 같은 기준), `not_reflected`(그 입력이 방송에 반영되지 않았는가), `min_vote_rounds`(결과 공개까지 한 투표 수의 하한)
  - `flood`는 채팅 폭주에 사연 보내기, 신청곡, 게시판 사연(주제 관련·무관, 방송 전·방송 중)을 함께 넣어 종류별 선별을 봅니다. 건수 기준은 2026-11-12 실행 20회에서 잡았습니다(`docs/ENGINE_TUNING_LOG.md` T-009)
    - 무관한 사연이 걸러지는지와 신청자 닉네임을 부르는지는 실제 LLM에서만 판정됩니다. 더미 LLM은 사연을 모두 관련 있다고 보고 고정 대본을 씁니다
    - 엔딩 곡으로 나간 신청곡은 반영 건수에 잡히지 않을 수 있습니다. 엔진이 끝난 뒤의 송출은 기록만 하기 때문입니다
  - 신청곡은 실제 백엔드처럼 새 신청이 다음 곡이 되고, 밀린 신청은 최근 것부터 나갑니다. 엔진이 소개를 이미 만들고 있던 곡은 밀려나도 그대로 나가고, 다시 틀지 않습니다
  - `config/scenarios/holdout/`은 검증용입니다. 설정값이나 프롬프트를 고칠 때는 돌리지 않고, 채택하려는 변경이 다른 주제·입력에서도 통하는지 볼 때만 돌립니다
- **설정값 비교** (`--set`, `--sweep`, `--variant`): 코드를 고치지 않고 값을 바꿔 돌립니다
  - 이름은 `config/chat_rules.yaml`의 항목(`flood_threshold`), 엔진 설정(`engine.target_buffer_sec`, `engine.max_concurrent_generations`, `engine.contract_version`), 시나리오의 방송 설정(`station.intensity`), 흉내 값(`sim.llm_quote_miss_rate`)입니다. `engine.contract_version=2`는 한 멘트에 입력 여러 건을 싣는 동작을 켭니다 — 흉내 백엔드는 두 버전을 모두 받습니다. 틀린 이름과 범위 밖 값은 실행 전에 거절합니다
  - `--set 이름=값`은 모든 회차에, `--sweep 이름=값,값`은 값마다 변형을 하나씩, `--variant 이름:설정=값,설정=값`은 여러 값을 함께 바꾼 변형을 만듭니다. 지금 설정은 `base`라는 변형으로 항상 같이 돕니다
  - 변형이 달라도 같은 회차 번호는 같은 seed입니다(입력 도착 시각, TTS·LLM 흉내 지연, 더미 대본이 같습니다). 그래서 회차끼리 짝지어 차이를 봅니다
  - 선별 기준, 인용 창(`reaction_window_sec`), 집계 언급은 사용자 실험의 조건입니다(CORNER_DESIGN 10절). 값을 훑어보는 것은 괜찮지만 한 값으로 굳히지 않습니다
- **출력** (`var/scenario/<실행 시각>/<시나리오>/` — 변형이 여럿이면 `<실행 시각>/<변형>/<시나리오>/`)
  - `run-N/transcript.md`: 송출 시각 순 대본. 코너, 들어온 입력, 반영된 입력, 무음, 곡을 함께 보여 줍니다
  - `run-N/report.md`: `onair-report` 지표, 무음, 말과 곡의 흐름, 기대 결과
    - 말 비율: 말 시간 ÷ (말 + 곡)
    - 곡 사이 토크: 곡과 곡 사이 멘트 길이의 중앙값. 첫 곡 전 오프닝과 마지막 곡 뒤 엔딩은 넣지 않습니다
    - 곡 연속: 곡 소개만 사이에 두고 곡이 이어진 횟수
    - 코너 변경: 버튼마다 버린 멘트 수, 그대로 나간 분량, 고른 코너 첫 멘트의 제출·재생·청취까지 걸린 시간 (`report.json`의 `sim.corner_skips`)
    - 페르소나 전환: 버튼마다 버린 멘트 수, 이전 DJ의 목소리로 그대로 나간 분량, 새 DJ 첫 멘트의 제출·재생·청취까지 걸린 시간, 엔진이 받아들였는지 (`report.json`의 `sim.persona_switches`)
    - 형식 전환: 버튼마다 새 형식의 첫 코너, 버린 멘트 수, 이전 형식으로 그대로 나간 분량, 첫 멘트의 제출·재생·청취까지 걸린 시간 (`report.json`의 `sim.format_switches`)
    - 투표: 투표마다 알린 시각, 창을 연·닫은 시각, 고민, 표 수, 그리고 결과까지 공개한 라운드 수와 점수 (`report.json`의 `sim.votes`, `sim.vote_rounds`, `sim.vote_score`)
  - `run-N/metrics.sqlite`: 계측 DB. 실제 LLM이면 `llm_log`에 프롬프트와 출력까지 남습니다. 한 작업만 다른 모델로 돌리려면 `--llm-tasks <YAML 파일>`을 줍니다(꼴은 `pipeline.llm_tasks`와 같고, `run.json`에 남습니다)
  - `run-N/run.json`: 재현 정보 — 시나리오(덮어쓴 흉내 값 포함), seed, git 커밋과 커밋하지 않은 변경 여부, 변형과 덮어쓴 설정, LLM. 규칙을 덮어썼으면 그 회차가 쓴 `chat_rules.yaml`도 같이 남습니다
  - `summary.md`: 회차별 핵심 지표, 기대 결과 통과 회차
  - `issues.csv`: 빈 문제 기록표
  - `--tts gemini`: 회차마다 멘트 오디오 재생 목록 `broadcast.m3u` (곡은 없습니다)
  - `review.html`: 대본 검토 페이지 (아래)
  - `session.json`: 실행 한 번의 기록 — 명령, 커밋, 변형, 목적(`--note`). 커밋하지 않은 엔진 변경이 있으면 `worktree.diff`로 같이 남깁니다
  - `compare.md`, `compare.json`: 변형이 여럿일 때 `base` 대비 지표 비교 (아래 "튜닝 도구")
  - `var/scenario/ledger.jsonl`: 실행할 때마다 변형 × 시나리오마다 한 줄(지표 평균·표준편차, 커밋, 설정)을 덧붙이는 장부
- **대본 검토 페이지** (`onair-review`, 관리자용): 실행기는 무음·반영·기대 결과처럼 형식만 판정합니다. 같은 말 반복, 흐름 단절, 청취자 글 오해, 지어낸 사실처럼 읽어야 아는 문제는 사람이 이 페이지에서 잡습니다
  - 실행이 끝나면 `<실행 시각>/review.html`이 만들어집니다. 서버 없이 브라우저로 엽니다
  - 수정 전·후처럼 여러 실행을 한 페이지에 모으려면: `onair-review var/scenario/<전> var/scenario/<후> --label 수정전 --label 수정후 -o review.html`. `played.json`이 없는 예전 회차는 `transcript.md`를 읽습니다
  - **검토**: 멘트를 누르고 분류(반복, 흐름 단절, 청취자 오해, 지어냄, 전환 어색, 질문 남발, 길이, 소리·발음, 좋음)와 메모를 답니다. j/k로 이동, 1~9로 분류. 같은 첫머리, 직전 8개와 비슷한 멘트, 질문으로 끝나는 멘트 3번 연속, 주제 다시 소개는 자동 표시로 먼저 짚습니다(판정이 아니라 볼 곳). 곡마다 직전 곡 뒤 말 길이를 보여 주고 15초 미만이면 강조합니다
  - **비교**: 블라인드로 같은 시나리오에서 출처가 다른 두 회차를 무작위로 나란히 보여 줍니다. 더 자연스러운 쪽을 고르면 직전 쌍을 공개하고 다음 쌍으로 넘어갑니다. 지표가 좋아져도 귀로는 나빠졌을 수 있는 변경(말이 짧아지는 변경 등)을 판단할 때 씁니다
  - 표시는 그 브라우저(localStorage)에만 저장됩니다. **표시 CSV**(issues.csv 형식, 같은 시나리오의 재현 회차 수 포함)와 **비교 CSV**로 내보내고, 다른 사람과는 **백업**·**불러오기**로 나눕니다
- **비용**: 실제 LLM을 쓰면 시작 전에 예상 호출 수를 보여 주고 확인을 받습니다(`--yes`로 생략). 30분 방송 1회의 LLM 비용은 약 1~2센트로 추정합니다(2026-11-07 실측: 호출당 입력 약 630~930, 출력 약 130토큰)
- **한계**: 회차가 실시간으로 돌기 때문에 30분 방송은 30분 걸립니다. 동시 실행 수(`--parallel`)를 늘리면 전체 시간이 줄어듭니다. 엔진이 끝난 뒤 대기열에 남은 송출은 기다리지 않고 기록만 합니다. 그래서 `--minutes`로 짧게 줄인 방송은 도구 점검에만 씁니다 — `--minutes 6`은 곡 두 개로 분량이 차서 1분쯤에 끝납니다
- **동시 실행**: 모든 회차가 한 프로세스의 이벤트 루프에서 돕니다. 루프가 밀리면 엔진의 타이머가 늦게 깨어나 생성 시간과 반영 시간이 길게 재집니다
  - 회차의 계측 DB는 디스크 동기화 없이 쓰고(동기화를 켠 채 동시 30회를 돌리면 루프 지연 P95가 1.7초였습니다), 회차를 `--stagger`초(기본 1초) 간격으로 띄웁니다
  - 회차마다 루프 지연을 재서 `report.json`의 `sim.loop_lag_ms_p95`와 요약 표에 남깁니다. 250ms를 넘으면 실행 끝에 경고합니다 — `--parallel`을 줄여 다시 돌립니다
  - 2026-11-10 실측: 더미 LLM으로 flood 30분 방송을 동시 60회 돌리면 루프 지연 P95가 180~200ms이고, 같은 seed의 세그먼트 생성 P95는 동시 4회와 같았습니다(12.21초, 12.22초). 입력이 많은 시나리오는 60회를 넘기지 않습니다
  - 실제 LLM 실행은 한 번에 하나만, 동시 35회 이하로 돌립니다. 2026-11-11에 두 실행을 동시 70회씩 겹쳐 돌리자 시작 뒤 5분 동안 LLM 호출의 절반이 5초를 넘었고, 그 묶음의 세그먼트 생성 P95가 2.4~4.2초 길게 재졌습니다(루프 지연 경고는 뜨지 않았습니다). 동시 35회 단독 실행은 루프 지연 P95 62ms 이하였습니다 (docs/ENGINE_TUNING_LOG.md T-004)
  - 실제 TTS는 Gemini 한도가 동시 실행 수를 정합니다

### 튜닝 도구 (`onair-compare`, `onair-pairwise`)

설정값·프롬프트·코드를 바꿀 때의 절차와 판정 기준은 [docs/ENGINE_TUNING.md](../../docs/ENGINE_TUNING.md)에, 실험 기록은 [docs/ENGINE_TUNING_LOG.md](../../docs/ENGINE_TUNING_LOG.md)에 있습니다. 여기는 명령만 적습니다.

```powershell
python -m onair_engine.scenario.compare var/scenario/<시각>                 # 회차 간 편차 — 무엇이 노이즈인가
python -m onair_engine.scenario.compare var/scenario/<전> var/scenario/<후>   # 수정 전·후
python -m onair_engine.scenario.compare var/scenario/<--sweep 실행>           # base 대비 변형마다

python -m onair_engine.eval.pairwise var/eval/<전> var/eval/<후>              # 가려진 쌍 만들기
python -m onair_engine.eval.pairwise --tally var/pairwise/<시각>              # votes.csv를 채운 뒤 집계
python -m onair_engine.eval.pairwise var/eval/<전> var/eval/<후> --judge-llm claude --judge-model claude-sonnet-5-5
python -m onair_engine.eval.pairwise --blocks var/scenario/<전> var/scenario/<후> --limit 140 --judge-llm ...  # 곡 사이 말 전체끼리
python -m onair_engine.scenario.compare var/scenario/<전> var/scenario/<후> --refresh    # 실행 뒤에 생긴 지표를 채우고 비교
```

- **`onair-compare`**: 같은 회차 번호(같은 seed)끼리 짝지어 지표 차이를 봅니다
  - 차이의 평균이 회차 간 흔들림을 넘을 때만 개선·악화로 적습니다(짝 t 검정, 양쪽 95%, 3쌍 이상). 좋아지는 방향이 없는 지표(말 비율, 화제 전환 수)는 참고로만 나옵니다
  - 폴더 하나만 주면 지표별 평균·표준편차와 "구분되는 차이"(같은 회차 수로 두 조건을 견줄 때 이만큼은 달라져야 우연과 구분된다)를 보여 줍니다. 회차 수는 이 값을 보고 정합니다
  - `-o`로 마크다운을, `--json`으로 원자료를 파일로 씁니다. 표는 실험 기록에 그대로 붙일 수 있게 출처(폴더, 커밋, LLM, 덮어쓴 설정)를 머리에 적습니다
- **`onair-pairwise`**: 같은 persona·회차·단계의 대본 두 개를 어느 쪽이 고친 뒤인지 가린 채 보여 주고 나은 쪽을 고르게 합니다
  - `--blocks`는 `onair-scenario` 실행 폴더 두 개를 받아, 같은 시나리오·회차·자리의 곡과 곡 사이 말 전체를 견줍니다. 말이 이어지는지는 멘트 하나로는 볼 수 없습니다. `--limit`으로 시나리오마다 고르게 뽑습니다
- **`onair-compare --refresh`**: 실행 뒤에 추가된 지표(예: 고정 문구 "돌아왔어요" 횟수, 질문으로 끝난 멘트)를 회차의 `metrics.sqlite`에서 계산해 `report.json`에 채웁니다. 이미 있는 값은 건드리지 않습니다
  - `pairs.md`(읽을 것), `votes.csv`(가 / 나 / 같음을 적을 것), `key.json`(어느 쪽이 고친 뒤인지 — 고르기 전에 열지 않습니다)을 만듭니다. `--tally`가 선택을 되돌려 세고 `report.md`를 씁니다
  - 판정은 같음을 뺀 선택이 한쪽으로 치우쳤는지 봅니다(부호 검정, p < 0.05, 6쌍 이상). 먼저 보인 쪽을 고른 비율도 같이 나옵니다 — 50%에서 멀면 심사가 순서에 끌린 것입니다
  - `--judge-llm`을 주면 LLM이 고릅니다. 생성에 쓴 모델과 다른 모델을 씁니다. 사람이 고른 결과와 어긋나는지 가끔 확인합니다
  - 쌍 비교는 자연스러움만 봅니다. 길이 초과·말투 이탈 같은 규칙 위반은 `report.md`의 자동 지표 표(전·후)로 따로 확인합니다

### 심사 AI (`onair-judge`)

방송 하나의 대본과 채팅 기록을 기준 9개·세부 항목 36개로 채점합니다 (#320). `onair-scenario`의 실행 폴더를 그대로 읽습니다.

```powershell
python -m onair_engine.eval.judge var/scenario/<실행> --yes                    # 그 실행의 방송 전부
python -m onair_engine.eval.judge var/scenario/<실행>/aud_3/run-1 --only B,I --yes   # 방송 하나, 기준 둘만
python -m onair_engine.eval.judge var/scenario/<실행>/aud_3 --repeat 3 --yes         # 같은 방송을 세 번 — 판정이 흔들리는지
python -m onair_engine.eval.judge_defects var/scenario/<실행>/aud_3/run-1 --out var/judge-defects --yes   # 결함 주입
```

- **기준표** (`config/judge_rubric.yaml`): 기준, 비중, 항목, 항목마다 "문제"와 "문제가 아닌 것"의 정의, 봐주는 수(`allow`, `allow_rate`)
  - 비중: 방송 흐름 맥락 유지·청취자 소통 및 공감력·방송 진행의 완성도·콘텐츠 전달력 각 15, 구어체의 자연스러움·DJ 페르소나 및 개성·시간대·주제·청취자 적합성·언어적 정확성·TTS 구현 적합성 각 8
  - 항목마다 "문제 있음/없음"과 근거를 남깁니다. 1~5점 척도는 쓰지 않습니다 — LLM 점수는 가운데로 몰립니다. 기준 점수는 문제없는 항목의 비율이고, 총점은 기준 점수를 비중으로 더한 것입니다
  - 코드로 잴 수 있는 항목 10개(되풀이 인용, 한 사람 쏠림, 끊김, 표현 되풀이, 문장 길이, 말투, 곡 제목, 읽을 수 없는 문자, 멘트 길이, 다시 시작)는 심사 AI에 맡기지 않습니다 (`eval/judge_rules.py`)
  - `reference: true`인 항목은 참고용입니다. 결과에 적지만 점수에 넣지 않습니다 — 결함 주입에서 심사 AI가 믿을 만하게 잡지 못한 항목입니다
- **심사 AI에게 보여 주는 것**: 멘트(M)·청취자 글(C)·곡(S)에 번호를 붙인 기록, 방송 시각과 주제, DJ 설정. 청취자는 유형 이름이 드러나지 않게 L1, L2로 바꿉니다. 가상 청취자의 글에는 "쓸 때 듣던 것"이 붙어 무엇에 대한 반응인지 압니다
  - 방송 하나에 호출 10번입니다(기준별 7번, 언어·표기 1번, 청취자별 1번, 이름 가리고 DJ 맞히기 1번)
  - **DJ 맞히기**(E2 개성): 이름을 가린 대본을 보고 프리셋 다섯 가운데 누구인지 고르게 합니다. 틀리면 개성이 드러나지 않은 것입니다
- **근거 확인**: 심사 AI가 가리킨 번호가 기록에 있고 옮겨 적은 문장이 실제로 기록에 있을 때만 문제로 셉니다. 없는 문장을 근거로 댄 것은 버리고 그 수를 남깁니다
- **심사 모델**: 기본 `gemini-4-carbon`입니다. DJ와 다른 회사 모델을 씁니다 — 같은 모델은 자기 글에 후합니다. `--model`로 바꿉니다
- **출력**: 실행 폴더마다 `judge.json`(항목별 판정과 근거), 첫 폴더에 `judge.md`(상황별 기준 점수, 항목별 문제 수, 문제로 본 자리). `--name`으로 파일 이름을 바꿔 여러 채점을 나란히 둘 수 있습니다
- **결함 주입** (`onair-judge-defects`): 기록 하나에 결함을 하나씩 넣은 사본 31개를 만들고(글말투, 지어낸 말, 불만에 비꼬는 대응, 틀린 시각 인사, 사물 높임 등) 그 결함이 속한 기준만 채점해, 넣은 자리를 짚는지 봅니다. 기준표나 심사 모델을 바꾸면 다시 돌립니다
- **한계**
  - 점수는 절대 점수가 아닙니다. 같은 기준·같은 심사 모델로 잰 전후 비교에만 씁니다
  - "TTS 구현 적합성"은 대본만 봅니다. 실제 음성의 발음·억양·속도는 재지 못합니다
  - 시뮬레이션의 곡은 가짜 제목이라 "선곡"(F3)은 대부분 해당 없음으로 나옵니다

### 오디오 파일 관리

- 모든 TTS 출력은 `audio.CachedTts`를 거칩니다.
  - **원자적 쓰기**: `.이름.랜덤.tmp.확장자`로 쓴 뒤 교체합니다. 백엔드는 완성된 파일만 봅니다.
  - **캐시**: `pipeline.tts_cache_dir`(기본 `var/tts_cache`)에 텍스트 단위로 저장합니다. 접착 문구·filler처럼 반복되는 문장은 API를 다시 호출하지 않습니다.
  - **길이 실측**: `duration_ms`는 파일에서 잰 값입니다 (mutagen).
  - **멘트 끝 쉬는 시간**: `pipeline.pause_ms`만큼 무음을 끝에 붙입니다(운영 설정 700ms, 기본 0). 멘트가 숨 쉴 틈 없이 이어 붙는다는 실제 방송 피드백으로 넣었습니다. WAV를 내는 TTS(gemini, dummy)에만 붙고, 길이에 포함됩니다. 접착 문구에도 붙습니다. 값을 바꾸면 캐시를 따로 씁니다.
- 파일 정리 책임과 보존 기간은 [Redis 계약 문서](../../docs/ENGINE_REDIS_CONTRACT.md) 5.1절에 있습니다.

### Redis 전송

계약: [docs/ENGINE_REDIS_CONTRACT.md](../../docs/ENGINE_REDIS_CONTRACT.md)

```powershell
pip install -e ".[redis]"
wsl sudo apt install -y redis-server   # 로컬 Redis (최초 1회)
wsl redis-server --daemonize yes
onair-engine --transport redis
wsl redis-cli XRANGE engine:st_local_dev:out - + COUNT 5
```

- 세그먼트 제출과 요청 상태는 `engine:{station_id}:out`으로 나갑니다.
- 백엔드가 `engine:{station_id}:in`에 넣은 `request.arrived`는 요청 큐로, `station.closed`는 방송 정지로 처리됩니다.
- 테스트는 fakeredis를 쓰므로 Redis 서버 없이 `pytest`로 돌아갑니다.

#### 운영 모드 (`--serve`) — 호스트가 만든 방 띄우기

```powershell
onair-engine --transport redis --serve
```

- `engine:control`의 `station.created`마다 방을 하나씩 띄웁니다 (설정 파일의 `station`은 쓰지 않음). 페이로드 검증은 [packages/onair_schema](../../packages/onair_schema/) `StationCreated`로 합니다.
- 검증·형식 설정·보이스 확인·접착 요소 사전 렌더링을 통과하면 `station.started`(확정 주제), 아니면 `station.rejected`(`reason`, `detail`)를 그 방의 `:out`으로 보냅니다. 넣어 보는 명령은 계약 문서 3.3절에 있습니다.
- `pipeline.tts: gemini`(또는 `cartesia`)면 `persona.voice`가 그 제공자의 보이스 목록에 있는지 확인합니다.
- 받은 `station.created` 원문은 계측 SQLite `station_log`에 persona 사본으로 남습니다.
- 엔진 REST(아래)도 함께 열립니다.

### 엔진 REST — 방 생성 화면용 API

계약: [docs/ENGINE_REDIS_CONTRACT.md](../../docs/ENGINE_REDIS_CONTRACT.md) 6장. `127.0.0.1:8100`에만 열고, `/health`를 뺀 `/v1`은 `Authorization: Bearer {ONAIR_ENGINE_TOKEN}`이 필요합니다(토큰을 안 정하면 인증 없이 열립니다).

```powershell
onair-engine --api                                  # REST만 (Redis 불필요 — 방 생성 화면 개발용)
onair-engine --api --llm openai --llm-model gpt-6-luna   # 실제 LLM으로 초안 만들기
```

| endpoint | 하는 일 |
|---|---|
| `POST /v1/personas/drafts` | 폼(`PersonaForm`) → persona 초안 N개. 기본 말투는 폼 선택지에서 규칙으로, 이름·컨셉·예시 멘트 등은 LLM이 만든다. 스키마·안전(L2)·말투 이탈 검사에서 떨어진 초안만 최대 2회 다시 만든다 |
| `POST /v1/personas/check` | 호스트가 고친 persona — 스키마·L0·보이스 검사. 실패하면 `422 {"errors": [{"field", "reason"}]}` |
| `GET /v1/voices` | 폼의 보이스 선택지 — Gemini 보이스 중 한국어로 표시된 것. `?native_only=false`면 전체 |
| `GET /v1/engine/status` | 떠 있는 방, 진행 중 생성 수, 최근 10분 생성 지연 P95 |
| `GET /v1/stations/{id}/decisions?after=&limit=` | 결정 로그 페이지 (`next`를 다음 `after`로) |
| `GET /v1/stations/{id}/events?after=&limit=` | 엔진 패널 이벤트 — 화면에 쓸 `summary`와 구조화 `data` (`event_log`) |
| `GET /health` | 프로세스 생존 (인증 없음) |

- **더미 LLM(`pipeline.llm: dummy`)도 초안을 돌려줍니다.** API 키 없이 프론트·백엔드가 방 생성 흐름을 개발할 수 있습니다.
- 실측 (2026-10-09, `gpt-6-luna`): 초안 3개 12.8~14.8초. 응답 목표는 15초 `[예시]`, 상한은 `api.draft_timeout_sec`(30초)입니다.
- API 문서: 엔진을 띄운 뒤 `http://127.0.0.1:8100/v1/docs`

## 테스트 / 린트

```bash
pytest
ruff check .
```

## 구조 (설계 문서 8장과 대응)

```
src/onair_engine/
├── main.py           # 엔트리포인트 (설정 로드 → run_local)
├── manager.py        # EngineManager — 다중 스테이션 수명주기, 스테이션 이벤트 라우팅
├── engine.py         # StationEngine — 스테이션 1개의 컴포넌트 조립
├── domain.py         # 데이터 모델 (제출 페이로드 — 계약 대상, 판단 기록)
├── format/           # 형식·코너·단계 정의(spec), config/formats 로더, 클락
├── corners/          # 단계별 프롬프트 빌더(steps), 코너 진행 상태(run), persona 시스템 프롬프트(base)
├── scheduler/        # 편성 관리자 — 버퍼 관리, 순서 보장 제출
├── inputs/           # 청취자 입력 라우팅·풀·선별, 사연 판정, 이야기 갈래, DJ 선곡, 투표
├── pipeline/         # 프롬프트→LLM(L1)→인용 검사→L2→TTS→패키징, 더미 어댑터 포함
├── glue.py           # 접착 요소(코너 콜·마무리) 사전 렌더
├── catalog.py        # 로컬 개발·테스트용 더미 곡 목록 (곡 선정은 백엔드 — track.queued)
├── sources/rss.py    # RSS 수집기 — 분야별 주기 폴링, 메모리 캐시
├── bank.py           # onair-bank — 이야깃거리 데이터셋 만들기·색인·검색 (쓰는 쪽은 inputs/talk_bank.py)
├── api.py            # 엔진 REST
├── personas.py       # 방 생성 화면의 persona 초안 생성·검사
├── eval/             # 대본 평가, 심사 AI, 전후 비교 (onair-eval, onair-judge, onair-pairwise)
├── scenario/         # 시나리오 반복 실행과 비교 (onair-scenario, onair-compare, onair-review)
├── report.py         # 방송 지표 리포트 (onair-report)
├── transport.py      # 백엔드 어댑터 (stdout·http·redis, 운영은 redis)
└── telemetry.py      # SQLite 계측 (생성, 입력 상태, 선별, 코너, 송출 대본 등)
```

## 운영 설정

운영 엔진은 LLM `gpt-6-luna`(openai, 추론 강도 low)와 Gemini TTS를 씁니다. 실행 옵션은 [deploy/systemd/onair-engine.service](../../deploy/systemd/onair-engine.service), 나머지 설정은 [config/station.example.yaml](config/station.example.yaml)에 있습니다. 남은 확인 사항은 설계 문서 10장을 참고하세요.
