# onAIr 백엔드 (`apps/backend`)

FastAPI 서버 하나가 화면의 API, 엔진과의 Redis 이벤트, 신청곡 음원 준비, FFmpeg HLS 송출을 맡습니다.

| 문서 | 내용 |
| --- | --- |
| [방송 생성·종료](../../docs/BACKEND_STATION_CREATION.md) | 방송 만들기, 첫 노래, 내 DJ, 종료 정리 |
| [다중 방송](../../docs/BACKEND_MULTI_STATION.md) | 채널 구조, 용량 측정 |
| [방송 처리·복구](../../docs/BACKEND_BROADCAST_RUNTIME.md) | 송출 시각, 웹소켓, 자막, 버퍼와 폴백, 재시작 |
| [곡 이벤트](../../docs/BACKEND_TRACK_EVENTS.md) | 곡 소개, 곡 순서, DJ 선곡 |
| [Lavalink 운영](../../docs/BACKEND_LAVALINK.md) | YouTube 음원 받기 설치와 장애 처리 |
| [엔진 계약](../../docs/ENGINE_REDIS_CONTRACT.md) | 엔진과 주고받는 이벤트와 REST |

## 실행

Python 3.12 이상, FFmpeg(FFprobe 포함), Redis가 필요합니다. 아래는 Windows PowerShell 기준이고,
macOS/Linux에서는 가상환경 실행 파일이 `.venv/bin/python`입니다.

저장소 루트에서 Redis를 켭니다.

```powershell
docker compose up -d redis
docker compose exec redis redis-cli ping   # PONG
```

백엔드를 설치하고 실행합니다.

```powershell
cd apps/backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ../../packages/onair_schema -e .
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m app
```

- `http://127.0.0.1:3000/health`: 서버가 살아 있는지 확인합니다. Redis가 꺼져 있어도 200입니다.
- `http://127.0.0.1:3000/health/redis`: Redis에 연결되면 200, 아니면 503입니다.
- `http://127.0.0.1:3000/docs`: 전체 API와 입력 형식입니다.

**백엔드는 프로세스 하나로만 실행합니다** (`--workers 1`). 엔진 이벤트 수신, HLS 송출, 웹소켓 감시가 프로세스 안에서 돌기 때문에
같은 채널을 쓰는 백엔드를 둘 이상 띄우면 안 됩니다.

### 주요 설정

전체 목록과 설명은 [.env.example](.env.example)에 있습니다. OS 환경변수가 `.env`보다 우선합니다.

| 변수 | 설명 |
| --- | --- |
| `ONAIR_STATION_IDS` | 방송 채널 목록(쉼표 구분). 비우면 `ONAIR_STATION_ID` 하나만 씁니다 |
| `ONAIR_REDIS_URL` | 엔진과 같은 Redis. `REDIS_URL`보다 우선합니다 |
| `ONAIR_AUDIO_DIR` | 엔진과 함께 쓰는 오디오 폴더(절대 경로). 기본값은 `apps/engine/var/audio` |
| `ONAIR_ENGINE_API_URL`, `ONAIR_ENGINE_TOKEN` | 엔진 REST 주소와 토큰 |
| `ONAIR_FFMPEG` | FFmpeg가 PATH에 없을 때 실행 파일의 절대 경로 |
| `ONAIR_TRACK_INTRO_ENABLED` | `1`이면 DJ가 곡을 소개한 뒤 곡이 나갑니다. 기본값은 `0` |
| `ONAIR_LAVALINK_URL`, `ONAIR_LAVALINK_PASSWORD` | 신청곡과 DJ 선곡의 음원 받기 |
| `ONAIR_JWT_SECRET` | 로그인 토큰 서명 값. 운영에서는 반드시 임의의 긴 값으로 바꿉니다 |

`ONAIR_JWT_SECRET`의 기본값은 저장소에 공개돼 있어 그대로 두면 누구나 로그인 토큰을 만들 수 있습니다(시작할 때 경고 로그가 남습니다).
값을 바꾸면 이미 발급한 토큰은 모두 무효가 됩니다.

### 방송까지 함께 실행하기

백엔드를 켜 둔 채 새 터미널을 저장소 루트에서 열고, 엔진을 같은 가상환경에 설치해 실행합니다.
API 비용 없이 확인하는 방법이며 더미 TTS라 소리는 무음입니다. 실제 음성은 [엔진 README](../engine/README.md)의 LLM·TTS 설정을 따릅니다.

```powershell
apps/backend/.venv/Scripts/python.exe -m pip install -e "apps/engine[redis,api]"
cd apps/engine
$env:ONAIR_REDIS_URL = "redis://127.0.0.1:6379/0"
..\backend\.venv\Scripts\python.exe -m onair_engine --serve --transport redis --llm dummy --tts dummy
```

[프론트엔드](../frontend/README.md#실행)를 켜고 http://127.0.0.1:18080 에서 로그인한 뒤 **방송 시작하기**로 방송을 만듭니다.

끌 때는 엔진, 프론트엔드, 백엔드 순서로 Ctrl+C를 누르고 `docker compose stop redis`를 실행합니다. Redis 데이터는 볼륨에 남습니다.

| 증상 | 조치 |
| --- | --- |
| `npm.ps1` 실행 정책 오류 | `npm` 대신 `npm.cmd`를 씁니다 |
| 포트가 이미 사용 중(WinError 10048) | 이미 켜진 서버를 쓰거나 그 터미널에서 Ctrl+C로 끕니다 |
| FFmpeg를 찾지 못함 | `ONAIR_FFMPEG`에 절대 경로를 넣습니다 |
| 소리가 안 나옴 | 엔진이 더미 TTS인지 보고, `/api/stations/{station_id}/stream/state`의 `status`와 `error`를 확인합니다 |
| HLS publisher stopped | 백엔드 로그에서 원인을 보고 백엔드를 다시 실행합니다 |

## 코드 구조

```
app/
├── main.py, __main__.py, config.py   앱 조립과 HLS 파일 제공, 실행, 환경변수
├── redis_connection.py               시작·종료: Redis 연결, 채널별 작업 시작
├── station_runtime.py                채널 하나가 쓰는 저장소와 작업 묶음
├── stations.py, station_lifecycle.py 방송 생성·목록·종료, 종료 감지와 정리
├── api.py, requests.py               방송 상태, 채팅·사연 접수, 시청자 수, 자막
├── realtime.py                       변경 알림 웹소켓
├── messaging/                        엔진 이벤트 수신과 검증
├── streaming/                        FFmpeg HLS 송출, 송출 기록, 곡 순서, 폴백 음원
├── music.py, youtube_worker.py       곡 검색, 음원 받기와 변환, 대기열 등록
├── track_names.py, song_fit.py       곡 제목·가수 다듬기, 신청곡이 방에 맞는지 엔진에 묻기
├── first_song.py, dj_picks.py        첫 노래 준비, DJ 선곡
├── skips.py, votes.py                곡 넘기기 투표, 코너 투표
├── auth.py, users.py, account.py     로그인, 게스트·어드민 참가, 계정 설정
├── personas.py                       내 DJ
├── board.py, board_stories.py        게시판, 게시판 사연을 엔진에 보내기
├── replays.py, notifications.py      다시듣기, 알림
└── test_controls.py                  어드민 테스트 화면의 코너·페르소나·형식 전환
scripts/
├── test.ps1                          테스트 실행
└── load/                             여러 채널 동시 송출 부하 측정
```

## API 요약

입력 형식과 응답은 `/docs`에서 봅니다. 방송별 경로는 모두 `/api/stations/{station_id}/...` 아래에 있습니다.

| 기능 | 경로 |
| --- | --- |
| 계정 | `/api/auth/*`, `/api/account*`, `/api/me/personas*` |
| 방송 | `/api/stations`, `/api/stations/mine`, `/api/stations/{station_id}`, `.../stop` |
| 방송 만들기 | `/api/voices`, `/api/personas/drafts`, `/api/personas/check`, `/api/tracks/search` |
| 청취 화면 | `.../stream/state`, `.../captions`, `.../dj`, `.../presence`, `WS /ws/stations/{station_id}` |
| 채팅·사연 | `.../requests`, `.../requests/{request_id}/state`, `.../requests/{request_id}/history` |
| 신청곡 | `.../tracks`, `.../tracks/search`, `.../tracks/queue`, `.../tracks/access` |
| 투표 | `.../skip`(곡 넘기기), `.../votes/*` |
| 다시듣기 | `.../replays`, `/api/replays/*` |
| 게시판·알림 | `/api/board/*`, `/api/notifications*` |
| 어드민 테스트 | `.../corner-skip`, `.../persona`, `.../format`, `.../decisions`, `.../events` |
| 송출 확인 | `.../broadcast/queue`, `.../broadcast/segments/{segment_id}/state` |
| 오디오 | `/hls/{station_id}/index.m3u8`, `/hls/{station_id}/vod/{session_id}/index.m3u8` |

- 잘못된 입력은 422, Redis 장애는 503입니다.
- CORS는 모든 origin을 허용하고 인증 쿠키는 쓰지 않습니다. 로그인은 `Authorization: Bearer` 토큰입니다.
- 새 앞부분(`/api`, `/hls`, `/ws`, `/health` 밖)의 경로를 만들면 `deploy/Caddyfile`에도 추가합니다 ([deploy/README.md](../../deploy/README.md)).

투표(#279, 계약 10.8절): `GET /api/stations/{station_id}/votes/current`(로그인)는 지금 투표와 내가 고른 선택지(`mine`), `POST /api/stations/{station_id}/votes/{vote_id} {option}`은 한 사람 한 표입니다. 같은 선택지를 다시 보내면 그대로 200, 다른 선택지는 409(`detail.mine`), 열리지 않았거나 닫힌 투표는 409, 없는 선택지는 422입니다. `/api/stations/{station_id}/stream/state`의 `currentVote`도 같은 투표를 싣습니다(표 수는 닫힌 뒤에만). 투표는 기준 멘트가 들리기 시작할 때 열리고 `window_sec` 뒤 닫히며, 그때 엔진에 `vote.result`를 보냅니다. 엔진의 이 코너(`dj_vs_listeners`)는 2026-12-01에 폐지해 새 방송에서는 투표가 열리지 않습니다(#404).

곡 넘기기(#405): 지금 듣는 사람의 절반 이상이 누르면 나오는 곡을 넘깁니다. 방송을 만든 사람은 혼자 바로 넘깁니다. 곡 시작 5초 뒤부터 끝나기 30초 전까지 누를 수 있습니다(`app/skips.py`).

다시듣기: `GET /api/replays/mine`은 내가 진행한 방송의 다시듣기를 모든 채널에서 모아 최신순으로 돌려줍니다. `/api/replays/bookmarked`도 모든 채널의 북마크를 북마크한 순서로 합칩니다. 북마크와 삭제(`/api/replays/{session_id}...`)는 세션→채널 색인(`backend:replay-stations`)으로 그 세션의 채널을 찾습니다. 다시듣기 항목에는 `stationId`가 들어 있습니다.

## 데모 참가 (게스트·어드민)

- `POST /api/auth/guest {name}`: 닉네임(20자 이하)만으로 비밀번호 없는 게스트 계정을 만들고 토큰을 돌려줍니다. 참가 중인 닉네임과 겹치면 409입니다. 게스트 참가는 24시간 뒤 끝나며(토큰도 함께 만료), 로그아웃하거나 만료되면 그 닉네임을 다시 쓸 수 있습니다.
- `POST /api/auth/admin {pin}`: `ONAIR_ADMIN_PINS`(`핀:닉네임` 쉼표 구분)에 있는 핀이면 그 어드민 계정으로 토큰을 돌려줍니다. 계정은 처음 들어올 때 만들고 이후에는 같은 계정을 씁니다. 설정이 비어 있으면 404, 틀린 핀이 같은 접속지에서 1분에 5번 넘으면 1분 동안 429입니다.
- 게스트·어드민 계정은 `.invalid` 도메인 키로 저장해 일반 가입·이메일 로그인과 겹치지 않습니다. 어드민 닉네임은 다른 가입·게스트 참가에서 쓸 수 없습니다.
- 방송 생성(`POST /api/stations`)은 설정한 채널 중 비어 있거나 끝난 첫 채널에 만듭니다. 진행 중인 방송이 있는 사용자는 409(`detail.station_id`에 그 방송), 모든 채널이 사용 중이면 503(`Retry-After: 30`)입니다. 같은 `Idempotency-Key`로 다시 보내면 같은 방송을 돌려줍니다.
- 방송은 정해진 방송 시간(30~60분)이 지나면 엔진이 엔딩을 내고 끝납니다. 그 전이라도 **방송 오디오(`/hls/{station_id}/...`) 요청이 5분 동안 하나도 없으면** 듣는 사람이 없다고 보고 끕니다(`app/station_lifecycle.py`의 `UNHEARD_STOP_SEC`). 사용자 정지와 같은 길(`stopping` → 엔진에 `station.closed`)로 갑니다.
  - 탭의 청취 하트비트(`/presence`)가 아니라 오디오 요청을 봅니다. 휴대폰에서 다른 앱을 켜거나 화면을 꺼도 소리가 나는 동안은 플레이어가 몇 초마다 재생 목록·조각을 받지만, 탭의 타이머는 멈출 수 있기 때문입니다.
  - 어드민 테스트 방송은 끄지 않습니다. 방송을 만든 직후와 백엔드가 다시 뜬 직후(마지막 요청 시각은 프로세스 메모리에 있어 잃는다)에도 5분은 기다립니다. 다시듣기(`/hls/.../vod/...`) 요청은 세지 않습니다.
- `GET /api/stations`: 로그인 필수. 진행 중인 방송 목록(`station_id`, `status`, `dj_name`, `topic`, `format`, `hls_url`, `hls_ready`, `listeners`, `created_at`, 내 방송 여부 `mine`). 끝난 방송과 빈 채널은 뺍니다. `GET /api/stations/mine`: 내가 진행 중인 방송, 없으면 `{station: null}`.
- 방송 생성(`POST /api/stations`)과 페르소나 초안·검사(`POST /api/personas/drafts`, `/check`)는 일반 회원과 어드민, 그리고 데모 기간에는 게스트도 쓸 수 있습니다(`app/auth.py`의 `GUESTS_CAN_BROADCAST = True`; `False`로 바꾸면 게스트는 403).
- 게스트가 나가면(`POST /api/auth/logout`) 진행 중인 그 게스트의 방송을 먼저 끄고 계정을 지웁니다. 계정이 지워지면 그 방송을 끌 사람이 없어, 방송 시간(30~60분)이 끝날 때까지 채널을 차지하기 때문입니다. 창만 닫고 나가면 방송은 정해진 방송 시간이 지나 저절로 끝납니다.
- `/api/auth/me`의 `isGuest`, `isAdmin`으로 구분합니다. 실제 핀은 `.env`나 서버 환경변수에만 둡니다.

## 채팅·사연 접수와 엔진 전달

`POST /api/stations/{station_id}/requests`는 요청을 Redis에 저장하면서 엔진에 `request.arrived`를 보냅니다.
202는 접수했다는 뜻이며 엔진이 처리를 끝냈다는 뜻은 아닙니다.

- `kind`는 `story`(기본), `chat`, `message`입니다. 청취 화면의 채팅은 `story`로 들어오고 엔진에는 `chat`으로 바꿔 보냅니다. `message`는 사연 보내기이며 1,000자까지입니다.
- 청취자는 토큰의 사용자로 정합니다. `listenerName`을 보내면 값과 상관없이 로그인한 사용자의 이름이 엔진에 전달되고, 빼면 익명입니다.
- 목록과 응답에는 청취자 ID 대신 내 요청인지(`mine`)만 싣습니다.
- 같은 `Idempotency-Key`와 같은 입력은 기존 요청을 돌려주고 다시 보내지 않습니다. 같은 키로 다른 입력을 보내면 409입니다. 응답을 받지 못했을 때는 같은 키로 다시 보냅니다.
- 상태는 엔진이 보낸 값(`pooled`, `inboxed`, `selected`, `reflected`, `not_on_air` 등)을 그대로 보여 줍니다. 엔진에서 오는 이벤트는 계약 v1과 v2를 모두 받습니다.

```powershell
$body = @{ prompt = "차분한 분위기로 부탁해요"; kind = "chat" } | ConvertTo-Json
$key = [guid]::NewGuid().ToString() # 다시 보낼 때는 이 값을 그대로 쓴다
$result = Invoke-RestMethod http://127.0.0.1:3000/api/stations/st_local_dev/requests -Method Post -ContentType 'application/json; charset=utf-8' -Headers @{ Authorization = "Bearer $token"; 'Idempotency-Key' = $key } -Body ([Text.Encoding]::UTF8.GetBytes($body))
Invoke-RestMethod ("http://127.0.0.1:3000/api/stations/st_local_dev/requests/" + $result.request.id + "/state")
```

게시판 사연은 방송 시작 때와 방송 중 새 글이 올라올 때 `board.story`로 엔진에 전달합니다. 사연토크 형식에서 `story_corner`가 있을 때만, 다중 방송에서는 새 글을 진행 중인 talk 채널 모두에 보내고, 한 채널에서 읽히면 나머지 채널에 `board.story.withdrawn`을 보내 한 번만 읽히게 합니다(이미 제출된 조각은 그대로 나갑니다). 아직 안 읽힌 최근 7일 안의 500자 이하 글을 최신순 30건까지 보내며 주제로 거르지는 않습니다. 이 기능이 처음 시작한 시각(`backend:board:stories-since`, 한 번만 기록)보다 먼저 쓴 글은 작성자가 방송 안내를 보지 못했으므로 보내지 않습니다. `request_ref`가 `story_`로 시작하는 멘트는 요청 상태에 기록하지 않고, `PUBLISHED`에서 읽힘으로 표시하고 작성자에게 알립니다. 방송 중 글을 지우면 `board.story.withdrawn`을 보냅니다.

## 신청곡과 음원

로그인한 사용자가 `POST /api/stations/{station_id}/tracks`로 YouTube 링크를 보내면
Lavalink로 받기 → MP3 변환 → 대기열 → HLS 송출 순서로 처리합니다. 지금 나오는 곡은 끊지 않습니다.
청취 화면에서는 링크를 넣거나 가수·곡 제목으로 검색해 최대 3개 후보에서 고릅니다. 검색만으로는 받거나 등록하지 않습니다.

- `Idempotency-Key`가 필요합니다. 같은 키와 링크로 다시 보내면 처음 응답을 돌려주고 중복 등록하지 않습니다. 같은 곡을 일부러 다시 틀 때는 새 키를 씁니다.
- 202는 대기열에 들어갔다는 뜻이며 재생을 시작했다는 뜻은 아닙니다. 신청곡의 상태는 그 음원의 송출로만 정해집니다.
- 청취자 신청(`source: request`)은 음원을 받기 전에 방 분위기에 맞는지 엔진에 묻고, 맞지 않으면 422 `{"detail": {"code": "song_not_fit"}}`로 거절합니다(계약 6.4절).
- `comment`(60자)를 넣으면 곡 소개에 쓰도록 엔진에 보냅니다. `anonymous: true`면 신청자 닉네임을 빼고 `익명`으로 소개합니다.
- 최대 길이는 기본 600초(`ONAIR_YOUTUBE_MAX_SECONDS`, 1~3600)입니다. 라이브와 길이를 모르는 영상은 거부합니다. 다운로드는 100 MiB까지, 받기와 변환은 각각 120초까지입니다.
- 오류: 401 로그인 필요, 404 방송 없음, 409 방송이 시작되지 않음·키 충돌, 422 링크 오류·분위기 불일치, 429 다른 곡을 받는 중, 502 영상 제한·받기 실패, 503 Redis·도구·저장소 사용 불가, 504 시간 초과. 실패한 곡은 대기열에 넣지 않습니다.
- 음원과 재시도 기록은 `ONAIR_AUDIO_DIR/{station_id}/youtube/`에 남습니다. 자동으로 지우지 않으므로 디스크 사용량을 관리해야 합니다.
- **뒤가 잘린 음원은 같은 곡의 다른 영상으로 바꿔 받습니다 (#339).**
  - 원인: Lavalink youtube 플러그인의 `/youtube/stream`은 지금 받을 수 있는 유일한 형식(itag 18, 360p 영상+오디오)을
    영상에 따라 첫 구간 약 11.86MB까지만 줍니다. 같은 영상은 다시 받아도 같은 자리에서 끊깁니다.
    운영 서버에서 3~7분 영상 30편 중 8편이 잘렸고, 옛 곡의 공식 영상과 라이브 영상에 몰려 있었습니다(2026-11-22).
  - 판단: 변환한 MP3를 재서 원래 길이보다 5초 넘게 짧으면 잘린 것으로 봅니다(로그 `is cut short: got ..s of ..s`).
  - 대체: 원래 제목에서 영상 종류를 알리는 말(Official, MV 등)을 빼고 `audio`를 붙여 다시 검색합니다.
    길이 차이가 15초 이내이고, 제목 낱말의 절반 이상이 겹치고, 판(라이브·리믹스·커버, `8D`·`432Hz` 같은 변형 등)이 같은 영상만 후보로 삼습니다.
    노래방·MR·반주(Inst.)·피아노 연주 같은 음원도 다른 판으로 봅니다. 제목에 표시가 있거나(붙여 쓴 `금영노래방`, `MR반주곡` 포함)
    올린 채널이 노래방·반주 채널이면 후보에서 뺍니다. 일본어 표기(`カラオケ`, `オルゴール`, `原曲歌手`)와 제목이 해시태그 묶음인 영상도 뺍니다
    (2026-12-01 운영 로그에서 실제로 뽑혔던 것들).
    같은 채널이 올린 영상, 음원·가사 영상, 길이가 가까운 영상 순으로 두 개까지 받아 봅니다. 쓰면 로그 `Playing .. in place of cut-short ..`를 남깁니다.
  - 실제 확인(2026-11-24, 운영 서버 Lavalink): 잘렸던 곡 10편 중 4편이 온전한 음원으로 바뀌었고, 2편은 후보 둘도 잘렸고,
    4편은 맞는 후보가 없었습니다(뮤직비디오와 음원의 길이 차이, 라이브 영상). 다른 곡이 뽑힌 경우는 없었습니다.
  - 곡 정보(`track_ref`, 제목, 가수, 썸네일)는 신청한 영상 그대로이고, 길이만 실제로 나가는 소리의 것입니다.
    곡 길이(`duration_ms`)는 항상 MP3를 잰 값으로 알립니다.
  - 맞는 영상이 없으면 502 `{"detail": {"code": "audio_truncated"}}`로 거부합니다. 뮤직비디오에만 있는 도입부 때문에
    음원과 길이가 15초 넘게 다른 곡이 여기에 해당합니다.
  - 잘린 곡은 받기와 변환을 한 번 더 하므로 신청 응답이 몇 초 늦어집니다.
  - **받기 자체가 실패한 영상도 같은 방법으로 바꿔 받습니다.** 곡 정보(제목·길이)는 알아냈는데 소리를 받지 못한 경우입니다
    (스트림 오류, 빈 응답, 시간 초과, 크기 초과 등). 후보를 고르는 기준은 잘린 곡과 같아 다른 곡으로 바꾸지는 않습니다.
    쓰면 로그 `Playing .. in place of failed ..`를 남깁니다. 맞는 영상이 없으면 원래 오류(502) 그대로입니다.
    곡 정보도 알아내지 못한 영상(삭제·비공개·길이 제한 초과·라이브)과 Lavalink 장애(503)는 찾지 않습니다.
- **곡 제목과 가수는 영상 제목과 채널 이름을 다듬어 알립니다** (`app/track_names.py`).
  - 영상 종류를 알리는 말을 뺍니다: `(Official Music Video)`, `[MV]`, `(Lyrics)`, 끝의 `Official Audio` 등.
    `(Live at Wembley)`처럼 어떤 녹음인지 알리는 괄호는 남깁니다.
  - 제목이 `가수 - 곡`이나 `가수 '곡'` 꼴이면 나눕니다. 어느 쪽이 가수인지는 채널 이름으로 정하고,
    가사·음원·기획사 채널이거나 제목에 `가사`·`Lyrics` 표시가 있던 가사 영상이면 앞쪽을 가수로 봅니다(#385). 그 밖에 채널이 어느 쪽과도 다르면 나누지 않습니다.
  - 채널 이름에서 `VEVO`, `- Topic`, `Official`을 뗍니다 (`NickDrakeVEVO` → `Nick Drake`).
  - 예: `Nick Drake - Pink Moon (Official Music Video)` / `NickDrakeVEVO` → 제목 `Pink Moon`, 가수 `Nick Drake`.
  - 곡 검색 결과(`POST .../tracks/search`)는 고를 때 구별할 수 있게 영상 제목 그대로 보여 줍니다.
  - 곡 검색은 세 곳에 있고 응답이 같습니다: 방송 중 신청곡(`POST /api/stations/{id}/tracks/search`, 로그인),
    방송 만들기의 첫 노래(`POST /api/tracks/search`, 방송을 만들 수 있는 계정), 게시판 글의 듣고 싶은 곡(`POST /api/board/tracks/search`, 게스트 포함).
    게시판 글은 고른 후보의 `url`을 `songRequestUrl`로 저장합니다.
  - **검색 한도**: 사용자당 60초에 10번입니다(`app/music.py`의 `SEARCH_LIMIT`·`SEARCH_WINDOW_SEC`). 세 곳이 한도를 함께 쓰고,
    넘으면 검색하지 않고 429 `{"detail": {"code": "search_limit"}}`와 `Retry-After`를 돌려줍니다.
    검색은 서버 IP로 YouTube에 나가므로, 몰려서 서버가 막히면 방송의 곡 받기까지 막히기 때문입니다.
    DJ 선곡과 대체 영상 검색은 세지 않습니다. 횟수는 프로세스 메모리에 있어 재시작하면 지워집니다.
    게스트는 새로 입장하면 새 사용자라 이 한도를 다시 받습니다 — 접속지(IP)별 한도는 두지 않았습니다.

```powershell
$headers = @{ Authorization = "Bearer $token"; 'Idempotency-Key' = [guid]::NewGuid().ToString() }
$body = @{ url = (Read-Host 'YouTube 링크') } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:3000/api/stations/st_local_dev/tracks" `
  -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 260
```

## 엔진 이벤트 수신과 HLS 송출

채널마다 수신 작업 하나가 `engine:{station_id}:out`을 읽습니다(소비 그룹 `backend`).

- 형식 검증 → 오디오 경로와 파일 확인 → 중복을 막으며 대기열에 저장 → XACK 순서입니다. 처리하지 못한 항목은 30초 뒤 다시 가져옵니다.
- 같은 ID에 내용이 다르거나 형식이 틀린 이벤트는 `engine:{station_id}:out:dead`에 옮깁니다. 파일이 없으면 세 번까지 다시 봅니다.
- 송출기는 세그먼트마다 음량을 맞추고 약 2초 조각(`ONAIR_HLS_SEGMENT_SECONDS`)으로 나눠 발행합니다. 대기열이 비면 무음을 내보냅니다(`ONAIR_FALLBACK_MODE=music`이면 폴백 음악).
- 다음 멘트가 없을 때 채우는 무음 조각은 기본 2초이고 `ONAIR_FILL_CHUNK_SECONDS`(0.25~4초)로 바꿉니다. 짧을수록 멘트가 준비된 뒤 빨리 이어지지만 조각이 늘어납니다. 로컬 측정에서 멘트가 기다린 시간은 0.5초일 때 최대 0.77초, 2초일 때 최대 1.75초였습니다.
- 모든 세그먼트는 첫 조각 발행 때 서버 방송 시각으로 엔진에 segment.started를 한 번 보냅니다(계약 10.6절). 그 시각이 되기 전에는 전달하지 않고, 복구로 다시 송출해도 처음 시각을 유지합니다.
- 엔진의 corner.changed(계약 10.7절)는 기준 세그먼트의 segment.started가 전달될 때 활성화되어 `/api/stations/{station_id}/stream/state`의 `currentCorner`(`corner`, `title`, `contract`)로 나갑니다. 기준 세그먼트가 송출되지 않으면 활성화되지 않고 이전 코너가 유지됩니다. 방송 중(`started`, `draining`)이 아니면 null입니다.
- 퇴출된 TS 조각은 60초 뒤 지웁니다. 원본 음원, 다시듣기, Redis의 중복 방지 기록은 자동으로 지우지 않습니다.

버퍼 계산, 재시작 때의 동작, 장애 복구는 [방송 처리·복구](../../docs/BACKEND_BROADCAST_RUNTIME.md)에 있습니다.

## 코너 연결 멘트와 BGM

`kind: glue`는 speech와 같은 멘트로 인코딩하며 `request_ref`가 있어도 요청 완료 상태로 연결하지 않습니다.
기존 ack는 하위 호환을 위해 허용합니다. glue는 낮은 priority를 보내도 FIFO 순서를 앞당기지 않습니다.
공유 glue 원본 파일은 재생 완료 시 삭제하지 않습니다.

`ONAIR_BGM_AUDIO`에 준비한 로컬 연주곡 경로를 지정하면 speech·ack·filler·glue 아래에서
BGM을 -15 dB로 낮춰 반복 믹싱하고 0.3초 페이드를 적용합니다. music에는 BGM을 섞지 않습니다.
음악 폴백 모드에서 별도 `ONAIR_FALLBACK_AUDIO`가 없으면 같은 BGM을 멘트 사이 폴백으로 사용합니다.
설정이 없으면 기존 송출을 유지합니다. 음원 선정은 팀에서 제공해야 하며 곡 위에 말하는 talk-over는 미지원입니다.

## 테스트

저장소 루트의 PowerShell에서 실행합니다. 통합 테스트에는 Redis, FFmpeg, 엔진 패키지(`pip install -e "apps/engine[redis,api]"`)가 필요합니다.

```powershell
./apps/backend/scripts/test.ps1                                # 단위 테스트
./apps/backend/scripts/test.ps1 -Integration -FFmpeg "ffmpeg"  # Redis·FFmpeg까지 쓰는 전체 테스트
```

- 스크립트가 실행 정책에 막히면 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./apps/backend/scripts/test.ps1 -Integration`으로 실행합니다.
- 파일 하나만 돌릴 때는 `apps/backend`에서 `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_music.py -v`를 씁니다. 통합 테스트까지 보려면 `$env:ONAIR_INTEGRATION_TEST = "1"`과 `$env:ONAIR_FFMPEG`를 먼저 설정합니다.
- 테스트는 고유한 방송 ID와 임시 서버·폴더를 쓰고 자기 데이터만 지웁니다. 외부 LLM·TTS·YouTube는 부르지 않습니다.
- 엔진과 주고받는 형식을 바꾸면 `test_broadcast_e2e.py`(송출), `test_captions_e2e.py`(자막), `test_music_intro_e2e.py`(곡 소개)를 꼭 돌립니다. 실제 엔진 코드로 만든 세그먼트를 백엔드가 송출하는지 확인합니다.
