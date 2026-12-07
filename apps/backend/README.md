# onAIr Backend — FastAPI / Redis / HLS

## 코너 연결 멘트와 BGM

`kind: glue`는 speech와 같은 멘트로 인코딩하며 `request_ref`가 있어도 요청 완료 상태로 연결하지 않습니다.
기존 ack는 하위 호환을 위해 허용합니다. glue는 낮은 priority를 보내도 FIFO 순서를 앞당기지 않습니다.
공유 glue 원본 파일은 재생 완료 시 삭제하지 않습니다.

`ONAIR_BGM_AUDIO`에 준비한 로컬 연주곡 경로를 지정하면 speech·ack·filler·glue 아래에서
BGM을 -15 dB로 낮춰 반복 믹싱하고 0.3초 페이드를 적용합니다. music에는 BGM을 섞지 않습니다.
음악 폴백 모드에서 별도 `ONAIR_FALLBACK_AUDIO`가 없으면 같은 BGM을 멘트 사이 폴백으로 사용합니다.
설정이 없으면 기존 송출을 유지합니다. 음원 선정은 팀에서 제공해야 하며 곡 위에 말하는 talk-over는 미지원입니다.

## YouTube 링크 음원 송출 (단일 방송 MVP)

로그인한 사용자가 `POST /api/stations/{station_id}/tracks`로 YouTube 링크 한 개를 등록하면,
Lavalink(OAuth + remoteCipher) 다운로드 → MP3 변환 → 기존 Redis 큐 → FFmpeg HLS 송출 순서로 처리합니다.
현재 음원을 중단하지 않습니다. 청취 화면의 신청곡 버튼에서 로그인한 사용자가 유튜브 링크를
등록하거나 가수·곡 제목으로 검색해 최대 3개 후보 중 선택할 수 있습니다.
방 생성 때 `first_song_url`(YouTube 링크)을 주면 첫 노래로 씁니다. 자세한 흐름은 `docs/BACKEND_STATION_CREATION.md`의 "첫 노래" 절을 참고하세요.
곡 이벤트와 소개 예약 모드는 [곡 이벤트 가이드](../../docs/BACKEND_TRACK_EVENTS.md)를 참고합니다.

### 화면에서 테스트

1. 방송을 만든 계정으로 로그인하고 `/listen`에서 재생 버튼을 누릅니다.
2. 채팅 입력창 옆 신청곡 버튼을 눌러 유튜브 영상 링크 또는 검색어를 입력합니다.
   검색어는 `검색`을 누른 뒤 제목·채널·길이를 비교해 후보 하나를 선택합니다.
3. `대기열에 추가` 또는 `선택한 곡 대기열에 추가`를 누르고 준비 완료 안내를 기다립니다.
   등록 성공은 즉시 재생을 뜻하지 않습니다. 검색만으로 다운로드나 등록이 시작되지는 않습니다.
4. 같은 링크로 실패 후 재시도할 때는 창을 닫지 않고 `다시 시도`를 누릅니다.
   같은 요청 키를 재사용합니다. 현재는 일반 청취자의 신청은 허용하지 않습니다.
5. 등록 음악은 별도의 오디오 큐에 저장되므로 기존 사연·무드 요청 목록에는 표시되지 않습니다.

### 준비

- `apps/backend`에서 `.venv\Scripts\python.exe -m pip install -e .`로 의존성을 갱신합니다.
- FFmpeg와 Java 17 이상, Lavalink를 준비합니다. 백엔드에는 Node.js가 필요하지 않습니다.
- [Lavalink 운영 가이드](../../docs/BACKEND_LAVALINK.md)에 따라 OAuth와 서명 서비스를 설정합니다.
  `ONAIR_LAVALINK_URL`, `ONAIR_LAVALINK_PASSWORD`를 백엔드 환경에 지정합니다.
- Redis, 백엔드(`--workers 1`), 엔진을 실행하고 로그인한 계정으로 방송을 생성합니다.
  방송 상태가 `started`, `ONAIR_HLS_ENABLED=1`이어야 합니다.
- 기본 최대 길이는 600초이며 `ONAIR_YOUTUBE_MAX_SECONDS`로 1~3600초 범위에서 조정합니다.
  라이브·길이 불명 영상은 거부합니다. 영상별 접근 제한은 Lavalink/YouTube 응답에 따릅니다. 다운로드는 최대 100 MiB입니다.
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

### PowerShell 호출

`$token`은 `/api/auth/login`에서 받은 **로그인한 사용자의 accessToken**으로 설정합니다.
주소·방송 ID는 현재 환경에 맞춥니다. 토큰을 저장소에 기록하지 않습니다.

```powershell
$base = 'http://127.0.0.1:3000'
$station = 'st_local_dev'
$videoUrl = Read-Host 'YouTube 링크'
$retryKey = [guid]::NewGuid().ToString()
$headers = @{ Authorization = "Bearer $token"; 'Idempotency-Key' = $retryKey }
$body = @{ url = $videoUrl } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$base/api/stations/$station/tracks" `
  -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 260
```

성공하면 `202`와 `segment_id`, `track`, `status: queued`, `hls_url`을 반환합니다.
응답은 다운로드·변환·큐 저장 이후 반환되며 재생 시작을 의미하지 않습니다.
같은 요청 재시도에는 **같은 `$retryKey`와 링크**를 사용합니다. 최초 접수 응답을 반환하며
재생을 중복 등록하지 않습니다. 같은 키로 다른 곡을 보내면 409입니다.
같은 곡을 의도적으로 다시 재생하려면 새 키를 사용합니다.

프론트 `/listen`에서 기존 방송을 재생하거나 `hls_url`을 HLS 플레이어로 열어 확인합니다.
큐 대기 시간과 방송 버퍼만큼 지연됩니다. 다운로드와 MP3 변환은 각각 120초 제한이며,
실패·취소 시 해당 자식 프로세스를 종료하고 불완전 파일은 큐에 넣지 않습니다.

오류: 401 로그인 필요, 404 방송 없음, 409 방송 미시작/키 충돌,
422 링크 형식 오류, 429 다운로드 처리 중, 502 영상 제한·다운로드/변환 실패,
503 Redis/도구/저장소 사용 불가, 504 시간 초과. 실패한 다운로드는 큐에 넣지 않으며 기존 방송과 폴백을 유지합니다.
YouTube 측 변경이나 네트워크 제한으로 다운로드가 실패할 수 있습니다.

오디오와 재시도 메타데이터는 `ONAIR_AUDIO_DIR/{station_id}/youtube/`에 보관합니다.
아직 자동 보존기간 정리가 없으므로 운영 시 디스크 사용량 관리가 필요합니다.
곡 준비·재생 시작 이벤트는 엔진에 전달합니다. 소개 연동은 엔진 지원 배포 후 활성화합니다.

### 검증

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -p test_music.py -v
# Redis와 FFmpeg가 준비된 경우 (ONAIR_FFMPEG도 설정)
$env:ONAIR_INTEGRATION_TEST = '1'
.venv\Scripts\python.exe -m unittest discover -s tests -p test_music.py -v
```

통합 테스트는 외부 다운로드만 로컬 테스트 음원으로 대체하고 실제 MP3 변환·Redis 큐·HLS
발행·TS 디코딩을 확인합니다. 실제 YouTube 접근 성공 여부는 위 API로 별도 확인합니다.

방송 생성·보이스·persona API 연결은 [단일 방송 생성 가이드](../../docs/BACKEND_STATION_CREATION.md)를 참고합니다.
공용 스키마 의존성이 추가되어 최초 설치 및 업데이트 시 저장소 루트에서
`apps/backend/.venv/Scripts/python.exe -m pip install -e packages/onair_schema -e apps/backend`를 실행합니다.

FastAPI가 엔진의 Redis 이벤트를 받아 방송 큐에 저장하고, FFmpeg로 HLS를 생성합니다.
`/health`는 서버 프로세스 응답 여부이며 방송 준비 완료를 의미하지 않습니다.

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

## 실행 (Windows PowerShell)

Python 3.12 이상에서, 저장소 루트 기준으로 한 단계씩 실행합니다.

1. `cd apps/backend`
2. `python -m venv .venv`
3. `.\.venv\Scripts\python.exe -m pip install -e ../../packages/onair_schema -e .`
4. `Copy-Item .env.example .env` (기존 .env가 있으면 생략)
5. `.\.venv\Scripts\python.exe -m app`

별도 PowerShell에서 `Invoke-RestMethod http://127.0.0.1:3000/health`로 확인합니다.
응답은 `{"ok":true,"service":"onAIr backend"}`입니다.
API 문서는 http://127.0.0.1:3000/docs 에서 확인합니다. 종료는 Ctrl+C입니다.

`python` 실행 시 버전이 출력되지 않거나 Microsoft Store가 열리면 실제 Python 실행 파일을 사용해야 합니다.
Codex에서 만든 .venv가 이미 있으면 5번부터 실행할 수 있습니다.
macOS/Linux에서는 가상환경 실행 파일이 `.venv/bin/python`입니다.

## 모듈 역할

- `app/main.py`: FastAPI 앱과 health 경로 정의
- `app/config.py`: 백엔드 폴더의 .env 로드, HOST/PORT 읽기 및 포트 검증
- `app/__main__.py`: 설정을 읽고 Uvicorn HTTP 서버 시작
- `pyproject.toml`: 엔진과 동일한 방식의 Python 버전 및 의존성 선언

기본값은 HOST=127.0.0.1, PORT=3000이며 OS 환경변수가 .env보다 우선합니다.
운영 서버에서는 `ONAIR_JWT_SECRET`을 반드시 임의의 긴 값으로 지정합니다. 기본값은 저장소에 공개돼 있어
그대로 두면 누구나 로그인 토큰을 만들 수 있고, 시작할 때 경고 로그가 남습니다. 값을 바꾸면 이미 발급한 토큰은 모두 무효가 됩니다.
방송 소비자와 HLS 발행기는 한 서버 프로세스에서만 실행합니다.

## API와 현재 한계

| API | 동작 |
| --- | --- |
| GET /health | 서버 생존 확인 |
| GET /api/stations/{station_id}/stream/state | 방송 상태, 대기 요청 수와 최장 대기시간 |
| GET /api/stations/{station_id}/requests | 로그인 필수. 요청 목록. 청취자 ID 대신 내 요청 여부(`mine`)를 돌려줌 |
| POST /api/stations/{station_id}/requests | 로그인 필수. prompt를 받아 202 반환. 청취자는 토큰으로 정하며 응답은 목록과 같은 형식 |
| POST /api/scheduler/tick | 버퍼 기준 정책 판단 및 방송 상태 갱신 |

다중 방송: 요청·상태 경로는 모두 `/api/stations/{station_id}/...` 아래에 있습니다 (예: `/api/stations/st_ch02/requests`). 방송 ID가 없던 옛 경로(`/api/stream/state`, `/api/requests` 등)는 프론트가 방송별 경로로 옮긴 뒤 지웠습니다(#161 7단계). `/api/scheduler/tick`은 디버그용이라 첫 채널만 봅니다.

투표(#279, 계약 10.8절): `GET /api/stations/{station_id}/votes/current`(로그인)는 지금 투표와 내가 고른 선택지(`mine`), `POST /api/stations/{station_id}/votes/{vote_id} {option}`은 한 사람 한 표입니다. 같은 선택지를 다시 보내면 그대로 200, 다른 선택지는 409(`detail.mine`), 열리지 않았거나 닫힌 투표는 409, 없는 선택지는 422입니다. `/api/stations/{station_id}/stream/state`의 `currentVote`도 같은 투표를 싣습니다(표 수는 닫힌 뒤에만). 투표는 기준 멘트가 들리기 시작할 때 열리고 `window_sec` 뒤 닫히며, 그때 엔진에 `vote.result`를 보냅니다.

다시듣기: `GET /api/replays/mine`은 내가 진행한 방송의 다시듣기를 모든 채널에서 모아 최신순으로 돌려줍니다. `/api/replays/bookmarked`도 모든 채널의 북마크를 북마크한 순서로 합칩니다. 북마크와 삭제(`/api/replays/{session_id}...`)는 세션→채널 색인(`backend:replay-stations`)으로 그 세션의 채널을 찾습니다. 다시듣기 항목에는 `stationId`가 들어 있습니다.

Node 서버와 package.json은 제거했습니다. 실행은 `python -m app`입니다.
`app/api.py`는 입력 모델과 HTTP 경로, 앱별 메모리 상태를 관리합니다.
`app/scheduler.py`는 기존 버퍼 정책의 순수 계산 함수입니다.
환경변수 STREAM_BUFFER_TARGET_SECONDS(45), REQUEST_RESPONSE_WINDOW_SECONDS(90)를 유지합니다.

정상 요청의 기존 JSON 필드 및 상태코드를 유지합니다. 잘못된 JSON/필드 입력은
기존 400 대신 FastAPI 기본 422(detail 배열)로 응답합니다.
음수/무한대/NaN 버퍼와 1 미만 목표 시간은 거부합니다.
CORS는 개발용 모든 origin을 허용하며 인증 쿠키는 허용하지 않습니다.
CORS preflight는 middleware가 200으로 처리합니다.

요청 목록과 엔진 세그먼트 큐는 Redis에 저장됩니다. 반드시 worker 1개로 실행합니다.
tick은 정책 판단만 수행하며 요청을 소비하거나 오디오를 생성하지 않습니다.
엔진은 --transport redis로 실행합니다. 프론트엔드 오디오는 HLS를 사용하며 POST /api/segments는 없습니다.

## 요청 접수와 엔진 전달

`POST /api/stations/{station_id}/requests`는 요청을 Redis에 저장하면서 엔진의 `request.arrived` 이벤트를 발행합니다.
신청곡은 `POST /api/stations/{station_id}/tracks`로 접수합니다. 음원 준비에 성공하면
서버가 신청곡 기록을 음원 큐와 함께 저장하며, 음원의 송출 상태가 해당 기록에 반영됩니다.
신청곡을 표시하기 위해 별도의 `/api/stations/{station_id}/requests` 요청을 보내지 않습니다.
본문에 `comment`(60자, 신청곡 전용)를 넣으면 곡 소개에 쓰도록 `track.queued` 앞에 `request.arrived`(`kind: song_request`)를 보냅니다. 없으면 보내지 않습니다.
`anonymous: true`(신청곡 전용)이면 신청자 닉네임을 기록과 엔진 이벤트에서 빼고, 엔진은 `익명`으로 소개합니다.
신청곡 상태는 음악 세그먼트의 송출로만 정해집니다. 곡 소개 멘트의 전이와 엔진의 `request.state`는 상태를 바꾸지 않고, 엔진 통보는 이력에 `accepted: false`로 남습니다.
kind는 story(기본), chat, message입니다. 엔진에는 계약 v2로 보내며 story는 chat으로 바꿔 보냅니다(엔진이 이미 채팅으로 읽던 값). 엔진→백엔드 이벤트는 계약 v1·v2를 모두 받습니다. v2 요청 상태(`pooled`, `inboxed`, `selected`, `reflected`, `not_on_air`, `cancelled` 등)는 엔진이 보낸 값 그대로 표시하고, `reflected`·`not_on_air`·`cancelled`도 대기 집계에서 뺍니다. 신청곡은 `mood`가 아니라 위의 신청곡 경로로 접수합니다. message 본문은 200자까지이며, listenerId는 받지 않고 토큰의 사용자로 기록합니다. listenerName을 보내면 값과 상관없이 로그인 사용자 이름을 request.arrived의 nickname으로 전달하고, 생략하면 익명으로 처리합니다. 초기 상태는 queued에서 requested로 변경했습니다.
엔진이 먼저 응답하면 POST에도 최신 상태가 반환될 수 있으며, 202 자체는 엔진 처리 완료를 뜻하지 않습니다.

```powershell
$body = @{ prompt = "차분한 분위기로 부탁해요"; kind = "chat" } | ConvertTo-Json
$key = [guid]::NewGuid().ToString() # 새 요청에만 새 키 생성. 재시도는 이 값을 재사용
$result = Invoke-RestMethod http://127.0.0.1:3000/api/stations/st_local_dev/requests -Method Post -ContentType 'application/json; charset=utf-8' -Headers @{ Authorization = "Bearer $token"; 'Idempotency-Key' = $key } -Body ([Text.Encoding]::UTF8.GetBytes($body))
Invoke-RestMethod ("http://127.0.0.1:3000/api/stations/st_local_dev/requests/" + $result.request.id + "/state")
```

같은 키·같은 입력은 기존 요청을 반환하고 재발행하지 않습니다. 같은 키·다른 입력은 409, 잘못된 입력은 422, Redis 장애는 503입니다.
응답 유실·시간 초과 시에도 같은 키로 재시도합니다. 헤더를 생략하면 매번 새 요청입니다.
목록과 개별 상태는 동일한 엔진 최신 상태를 반영하며 백엔드 재시작 후에도 유지됩니다.
방송 상태의 요청 통계는 rejected/expired/failed/played를 제외하며, Redis 장애 시 null 및 requestStatsAvailable=false가 됩니다.
상태 이력 및 MIXING/PUBLISHED/PLAYED 전이는 구현했습니다. 조회 목록·재시도 키의 자동 만료, 페이지네이션, 인증·본인 확인은 후속 작업입니다.
현재 엔진의 QUEUED 이벤트 발행 누락은 엔진 담당자와 조율해야 합니다. 프론트엔드는 요청 통계의 null과 새 초기 상태를 처리하도록 연동이 필요합니다.

## 회귀 검증

백엔드 폴더에서 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`.
테스트는 별도 임시 포트의 실제 HTTP 서버를 사용하고 종료합니다.

전체 계획은 [전환 계획](../../docs/BACKEND_MIGRATION.md)을 참고하세요.

## Redis 연결 확인 단계 (진행 중)

`REDIS_URL` 기본값은 `redis://127.0.0.1:6379/0`입니다.
기존 .env가 있어도 이 변수를 생략하면 기본값을 사용합니다.
서버 수명주기에서 비동기 Redis 클라이언트를 만들고 종료 시 연결을 정리합니다.

- GET /health: 서버 생존 확인 (Redis 중단 시에도 200)
- GET /health/redis: 실제 PING 성공 시 200 및 `{"ok":true,"redis":"connected"}`
- Redis 연결 실패/시간 초과: 503 및 `{"ok":false,"redis":"unavailable"}`

연결 확인 요청은 최대 약 3초로 제한합니다. 에러 응답에 연결 URL이나 비밀번호를 노출하지 않습니다.
실제 Redis 서버가 필요하며 Python redis 패키지 설치만으로 Redis 서버가 설치되지는 않습니다.
Docker Desktop 및 WSL 환경에서 Redis 컨테이너 실행을 확인했습니다.
단위 테스트의 Redis 클라이언트는 mock이며 실제 서버 연결 성공을 뜻하지 않습니다.

연결 확인 이후 엔진 metadata 소비와 세그먼트 큐 영속화를 추가했습니다. 아래 소비자 절을 참고하세요.
Redis 연동 전체 완료 후 두 번째 기능 커밋으로 묶습니다.

### Docker로 로컬 Redis 실행

Docker Desktop 설치 및 엔진 시작 후 저장소 루트에서 한 단계씩 실행합니다.

1. `docker compose up -d redis`
2. `docker compose exec redis redis-cli ping` → `PONG` 확인
3. 백엔드 폴더에서 서버를 재시작하고 `/health/redis` 확인

compose.yaml은 Redis 7.4 Alpine 이미지와 데이터 볼륨을 사용하고,
호스트의 127.0.0.1:6379에만 포트를 공개합니다. 로컬 개발용 설정입니다.
중지는 `docker compose stop redis`, 재시작은 `docker compose start redis`입니다.
중지 시 `/health/redis`는 503, 재시작 후 200으로 회복되는지도 확인합니다.
볼륨 데이터는 컨테이너 중지 후에도 유지됩니다.

설치 참고: https://docs.docker.com/desktop/setup/install/windows-install/

### 실제 Redis 검증 결과

- redis-cli PING: PONG
- FastAPI /health/redis: 200 connected
- Redis 중지: /health/redis 503 unavailable, /health 200
- Redis 재시작: FastAPI 재시작 없이 /health/redis 200 복구
- 자동 테스트 6개 통과 (Redis 단위 테스트 mock 검증과 실제 Docker 검증은 별도)

검증용 FastAPI 프로세스는 종료했고 Redis 컨테이너는 실행 상태로 유지합니다.

## Engine Redis 소비자 (세그먼트 수신 단계)

서버 lifespan이 소비자 태스크 1개를 시작하고 종료 시 취소·정리합니다.
`python -m app`은 worker 1개입니다. 별도 uvicorn 실행 시에도 --workers 1을 사용하고
같은 방송을 소비하는 백엔드를 중복 실행하지 마세요.

- `ONAIR_STATION_ID`: 기본 st_local_dev
- `ONAIR_STATION_IDS`: 다중 방송 채널 목록(쉼표 구분). 설정하면 `ONAIR_STATION_ID` 대신 쓰고 첫 번째가 기본 채널입니다. 채널마다 엔진 수신기, 종료 정리, HLS 송출기가 따로 돌고, 엔진 상태 조회와 유튜브 다운로드는 채널끼리 같이 씁니다. 방송 생성은 아직 기본 채널에만 합니다 (docs/BACKEND_MULTI_STATION.md)
- `ONAIR_AUDIO_DIR`: 공유 오디오 루트의 절대 경로. 생략하면 저장소 apps/engine/var/audio
- `ONAIR_REDIS_URL`: 엔진과 동일한 변수 이름 지원. 설정하면 기존 REDIS_URL보다 우선
- 엔진은 apps/engine에서 실행하며 transport.audio_dir가 백엔드 루트와 같은 실제 폴더여야 함

실제 키는 **engine:st_local_dev:out**이며 중괄호는 포함하지 않습니다.
consumer group은 backend, 시작 위치는 0-0입니다. 기존 pending은 30초 유휴 후 회수합니다.

수신 흐름: v1 envelope/metadata 검증 → 방송별 경로/파일 존재 확인 →
Redis의 segment hash와 FIFO list에 원자적 중복 방지 저장 → XACK.
동일 ID의 다른 내용은 격리합니다. 파일 누락은 30초 이상 간격으로 총 3회 시도합니다.
영구 오류는 engine:st_local_dev:out:dead에 기록한 뒤 ACK합니다.
request.state는 별도 Redis hash에 보관하며 오래된 pending이 새 상태를 덮어쓰지 않습니다.

확인 API:

- GET /api/stations/{station_id}/broadcast/queue: 저장된 세그먼트 개수와 앞 100개 (재생 가능한 HLS 버퍼를 뜻하지 않음)
- GET /api/stations/{station_id}/requests/{request_id}/state: 엔진에서 받은 상태, 미수신이면 404
- Redis 장애 시 위 API는 503

파일은 WAV/MP3 확장자·존재·빈 파일 여부와 경로를 검사합니다. 실제 코덱/길이 검증은
FFmpeg로 디코딩하며, HLS 길이는 실제 인코딩 결과를 사용합니다. 원본 파일은 수정·삭제하지 않습니다.
request.state 수신은 구현했지만 POST /api/stations/{station_id}/requests의 엔진 발행과 기존 요청 목록 상태 병합은 후속입니다.
중복 기록/큐는 자동 만료하지 않습니다. Redis 영속성은 Compose AOF/볼륨 설정에 의존합니다.

### 통합 테스트

저장소 루트에서 엔진을 테스트 환경에 설치합니다:
`apps/backend/.venv/Scripts/python.exe -m pip install -e "apps/engine[redis]"`

Redis가 실행된 상태에서 PowerShell:

```powershell
$env:ONAIR_INTEGRATION_TEST = "1"
apps/backend/.venv/Scripts/python.exe -m unittest discover -s apps/backend/tests -v
Remove-Item Env:ONAIR_INTEGRATION_TEST
```

통합 테스트는 localhost:6379의 UUID 테스트 방송 키만 사용하고 종료 시 해당 키만 지웁니다.
실제 엔진 파이프라인의 WAV 제출, 중복, ACK 전 장애 후 pending 회수, 경로 거부,
파일 누락 재시도, ID 충돌, 상태 순서 및 lifespan 소비 루프를 확인합니다.

검증 결과: 기존 회귀 및 실제 Redis/엔진 통합을 포함한 11개 테스트 통과.


## HLS 라이브 재생

FFmpeg를 먼저 설치하고 `ffmpeg -version`을 확인합니다. PATH에서 찾을 수 없으면
백엔드 .env의 `ONAIR_FFMPEG`에 ffmpeg.exe 절대 경로를 지정합니다.
`ONAIR_HLS_ENABLED=1`이 기본이며, Redis 수신만 검증하려면 0으로 설정합니다.
출력은 apps/backend/var/hls이며 `ONAIR_HLS_DIR`로 변경할 수 있습니다.

1. 저장소 루트: `docker compose up -d redis`
2. apps/backend: `.\.venv\Scripts\python.exe -m app`
3. apps/engine: 엔진 실행 환경에서 `python -m onair_engine --transport redis --tts dummy`
   (dummy는 무음입니다. 음성 확인에는 엔진의 실제 TTS 설정이 필요합니다.)
4. apps/frontend: .env.example을 참고해 `VITE_API_BASE_URL=http://127.0.0.1:3000` 설정 후 `npm run dev`
5. /listen 화면의 방송 재생 버튼을 누릅니다. 초기 버퍼 준비에 약 15초가 필요합니다.

- GET /api/stations/{station_id}/stream/state: HLS 준비 상태와 hlsUrl, 발행기 오류
- GET /hls/st_local_dev/index.m3u8: 라이브 목록 (준비 전 503)
- GET /hls/st_local_dev/{파일명}.ts: AAC 오디오가 담긴 TS
- 세그먼트별 음량 정규화 후 약 2초 조각 생성(`ONAIR_HLS_SEGMENT_SECONDS`, #359), 최소 24초 목록 유지
- 소스 경계에 DISCONTINUITY 삽입, 목록은 임시 파일에서 원자적으로 교체
- 큐가 비면 무음으로 방송 유지. 실제 청취는 발행보다 버퍼만큼 늦음

### 현재 범위와 한계

오디오 재생은 연동되어 있지만, 사연 전송·채팅·청취자 수·요청 상태 UI에는 아직 mock이 남아 있습니다.
화면의 연결 상태는 실시간 알림 웹소켓(`/ws/stations/{station_id}`) 연결이며 HLS 재생 여부와 별개입니다.
POST /api/stations/{station_id}/requests → 엔진 request.arrived 발행은 다음 단계입니다.
HLS에 마지막 조각을 발행한 뒤 큐에서 제거하며, 실제 청취 완료(PLAYED)를 의미하지 않습니다.
모든 세그먼트는 첫 조각 발행 때 서버 방송 시각으로 엔진에 segment.started를 한 번 보냅니다(계약 10.6절). 그 시각이 되기 전에는 전달하지 않고, 복구로 다시 송출해도 처음 시각을 유지합니다.
게시판 사연은 방송 시작 때와 방송 중 새 글이 올라올 때 `board.story`로 엔진에 전달합니다. 사연토크 형식에서 `story_corner`가 있을 때만, 다중 방송에서는 새 글을 진행 중인 talk 채널 모두에 보내고, 한 채널에서 읽히면 나머지 채널에 `board.story.withdrawn`을 보내 한 번만 읽히게 합니다(이미 제출된 조각은 그대로 나갑니다). 아직 안 읽힌 최근 7일 안의 500자 이하 글을 최신순 30건까지 보내며 주제로 거르지는 않습니다. 이 기능이 처음 시작한 시각(`backend:board:stories-since`, 한 번만 기록)보다 먼저 쓴 글은 작성자가 방송 안내를 보지 못했으므로 보내지 않습니다. `request_ref`가 `story_`로 시작하는 멘트는 요청 상태에 기록하지 않고, `PUBLISHED`에서 읽힘으로 표시하고 작성자에게 알립니다. 방송 중 글을 지우면 `board.story.withdrawn`을 보냅니다.
엔진의 corner.changed(계약 10.7절)는 기준 세그먼트의 segment.started가 전달될 때 활성화되어 `/api/stations/{station_id}/stream/state`의 `currentCorner`(`corner`, `title`, `contract`)로 나갑니다. 기준 세그먼트가 송출되지 않으면 활성화되지 않고 이전 코너가 유지됩니다. 방송 중(`started`, `draining`)이 아니면 null입니다.
중간 재시작 시 큐 선두 음원이 반복될 수 있습니다. 같은 방송에 백엔드를 중복 실행하면 안 됩니다.
Redis 조회 장애 중에는 무음을 공급하지만, 큐 제거/오류 기록 중 장애가 나면 발행기가 중단되어
복구 후 백엔드 재시작이 필요할 수 있습니다. /api/stations/{station_id}/stream/state의 error를 확인합니다.
현재 세션에서 퇴출된 TS는 60초 뒤 정리합니다. 이전 실행의 출력과 원본 음원,
Redis 중복 기록은 자동 만료하지 않아 장기 운영 전 보존 정책이 필요합니다.

### 검증

ONAIR_INTEGRATION_TEST=1과 ONAIR_FFMPEG를 설정하고 unittest를 실행하면
실제 엔진/Redis, WAV·MP3 인코딩, HLS 디코딩, 요청 전달·재시작·중복 방지를 포함한 17개 테스트를 실행합니다.
프론트엔드는 `npm.cmd run build`, `npm.cmd run lint`로 확인합니다.

#### 4주차 백엔드 통합 검증 (2026-09-29)

기존 테스트 14개와 추가한 `test_broadcast_e2e.py` 1개가 실제 로컬 Redis·FFmpeg 환경에서 모두 통과했습니다.
추가 테스트는 로컬 테스트 음원을 엔진의 RedisTransport로 전달한 뒤 별도 포트의 실제 백엔드 프로세스를 실행합니다.

- WAV → MP3 원본 세그먼트가 FIFO 순서로 공개되는지 확인합니다.
- 준비된 방송에 중간 접속하여 HTTP HLS를 FFmpeg로 디코딩하고, 출력 PCM이 무음이 아닌지 확인합니다.
- 각 TS의 HTTP 다운로드와 metadata 조회를 확인합니다.
- 원본 큐가 소진되면 무음이 공급되고 MEDIA-SEQUENCE가 증가하는지 확인합니다.
- Redis 대기 큐와 미확인 이벤트(pending)가 모두 비었는지 확인합니다.

백엔드 폴더에서 다음과 같이 단독 실행할 수 있습니다. Docker Redis가 실행 중이고 엔진 패키지가 설치되어 있어야 합니다.

```powershell
$env:ONAIR_INTEGRATION_TEST = "1"
$env:ONAIR_FFMPEG = (Get-Command ffmpeg).Source # PATH에 없으면 ffmpeg.exe 절대 경로 지정
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_broadcast_e2e.py -v
Remove-Item Env:ONAIR_INTEGRATION_TEST
```

약 30초가 소요되며 임시 백엔드와 UUID 테스트 방송 데이터는 종료 시 정리합니다. 기존 방송 데이터와 Redis 컨테이너는 유지합니다.
이 검증은 백엔드 송출 경로를 대상으로 하며 외부 LLM/TTS 호출, 브라우저 음질 청취, 장시간 무중단·장애 복구를 보장하지 않습니다.

#### 자막 관통 검증 (`test_captions_e2e.py`)

엔진의 실제 편성·대본·합성 경로(더미 LLM·TTS)로 멘트를 만들어 Redis로 보내고, 별도 포트의 백엔드가 송출한 뒤
`GET /api/stations/{id}/captions`에 엔진이 쓴 대본이 그대로 나오는지 확인합니다. 세그먼트를 손으로 만들지 않으므로
엔진이 대본(`text`)을 싣지 않거나 백엔드가 받지 못하면 실패합니다 — 백엔드만 대본을 받게 만들고 엔진은 싣지 않아
운영에서 자막이 뜨지 않았던 일을 막으려고 둡니다. 엔진·백엔드 계약을 바꾸면 이 테스트를 함께 돌립니다. 약 5초 걸립니다.

```powershell
$env:ONAIR_INTEGRATION_TEST = "1"
$env:ONAIR_FFMPEG = (Get-Command ffmpeg).Source
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_captions_e2e.py -v
Remove-Item Env:ONAIR_INTEGRATION_TEST
```

## Windows에서 실제 음성 테스트 (처음부터 실행)

아래는 백엔드 3000, 프론트엔드 18080 포트를 사용하는 수동 청취 테스트입니다.
엔진 REST는 8100, Lavalink는 2333, Redis는 6379를 사용합니다.
자동 테스트가 임시 서버에 빈 포트를 배정하는 동작은 그대로 유지합니다.
기존 `.env.local` 또는 PowerShell 환경변수에 다른 포트가 남아 있으면 함께 변경하고
백엔드·프론트엔드를 재시작하세요. `.env`보다 셸 환경변수가 우선합니다.
각 터미널은 저장소 루트에서 시작합니다. 서버가 이미 실행 중이면 중복 실행하지 않습니다.
Python 3.12 이상, Node.js, Docker Desktop, FFmpeg가 설치되어 있어야 합니다.

### 최초 1회: 패키지 준비

저장소 루트 PowerShell에서 실행합니다. 기존 .venv가 있으면 생성 명령은 생략합니다.

```powershell
python -m venv apps/backend/.venv
apps/backend/.venv/Scripts/python.exe -m pip install -e ./apps/backend -e "./apps/engine[redis,tts]"
Push-Location apps/frontend
npm.cmd ci
Pop-Location
```

FFmpeg는 `ffmpeg -version`으로 확인합니다. 찾을 수 없으면 아래 백엔드 실행 명령의
`$env:ONAIR_FFMPEG = "ffmpeg"` 값을 설치된 ffmpeg.exe의 절대 경로로 바꿉니다.

### 1. Docker와 Redis

Docker Desktop을 열고 엔진 시작이 완료된 뒤 저장소 루트에서 실행합니다.

```powershell
docker compose up -d redis
docker compose exec redis redis-cli ping
```

`PONG`이 나와야 합니다. Docker는 Redis를 실행하며 나머지 프로그램은 아래 터미널에서 실행합니다.

### 2. 터미널 1: 백엔드

```powershell
cd apps/backend
$env:PORT = "3000"
$env:ONAIR_REDIS_URL = "redis://127.0.0.1:6379/0"
$env:ONAIR_STATION_ID = "st_local_dev"
$env:ONAIR_HLS_ENABLED = "1"
$env:ONAIR_FFMPEG = "ffmpeg"
.\.venv\Scripts\python.exe -m app
```

이 터미널을 실행 상태로 둡니다. http://127.0.0.1:3000/health/redis 에서
`{"ok":true,"redis":"connected"}`를 확인합니다.

### 3. 터미널 2: 프론트엔드

새 PowerShell을 저장소 루트에서 열어 실행합니다.

```powershell
cd apps/frontend
$env:VITE_API_BASE_URL = "http://127.0.0.1:3000"
$env:VITE_HLS_URL = ""
npm.cmd run dev -- --host 127.0.0.1 --port 18080 --strictPort
```

http://127.0.0.1:18080/listen 을 열고 방송 상태가 준비됨으로 바뀌면 재생 버튼을 누릅니다.
초기 준비에는 약 15초가 걸립니다. 엔진 음원이 아직 없으면 기본적으로 무음이 재생됩니다. `ONAIR_FALLBACK_MODE=music`으로 설정하면 폴백 멜로디를 사용할 수 있습니다. 다음 멘트가 아직 없을 때 채우는 무음 조각은 기본 2초이고 `ONAIR_FILL_CHUNK_SECONDS`(0.25~4초)로 바꿀 수 있습니다. 짧을수록 멘트가 준비된 뒤 빨리 이어지지만 조각 파일과 경계가 늘어납니다. 로컬 측정에서 0.5초는 멘트가 준비된 뒤 기다린 시간이 최대 0.77초(2초일 때 1.75초)였고, 브라우저 재생 오류는 늘지 않았습니다.

### 4. 터미널 3: 실제 음성 생성

새 PowerShell을 저장소 루트에서 열어 실행합니다.

```powershell
cd apps/engine
$env:ONAIR_REDIS_URL = "redis://127.0.0.1:6379/0"
..\backend\.venv\Scripts\python.exe -m onair_engine --transport redis --tts edge --max-segments 10
```

`edge`는 인터넷으로 실제 음성을 합성하고, `dummy`는 무음을 만듭니다.
현재 예시 설정의 대본 생성은 dummy이므로 정해진 예시 문장을 실제 목소리로 읽습니다.
생성이 끝나도 방송 버퍼만큼 늦게 들립니다. 모든 음원을 소비하면 폴백으로 돌아갑니다.
생성 수 제한 없이 실행하려면 `--max-segments 10`을 생략하고 종료할 때 Ctrl+C를 누릅니다.

### 자주 발생하는 오류

| 증상 | 조치 |
| --- | --- |
| npm.ps1 실행 정책 오류 | `npm` 대신 `npm.cmd` 사용. 실행 정책 변경은 불필요 |
| WinError 10048 / Port 18080 is already in use | 해당 포트에 서버가 이미 실행 중. 기존 화면/health를 확인하고 기존 서버를 사용하거나, 해당 서버 터미널에서 Ctrl+C 후 재실행 |
| edge TTS 의존성 오류 | 최초 패키지 설치 명령의 `engine[redis,tts]`를 같은 가상환경에 설치 |
| FFmpeg not found | ONAIR_FFMPEG에 설치된 ffmpeg.exe 절대 경로 지정 |
| 소리가 안 나옴 | 재생 버튼·PC 음소거·엔진 로그와 /api/stations/{station_id}/stream/state의 status, error 확인 |
| HLS publisher stopped | 백엔드 오류 로그 확인 후 해당 백엔드만 Ctrl+C로 종료하고 재실행 |

방송 상태 URL: http://127.0.0.1:3000/api/stations/st_local_dev/stream/state
정상 준비 상태는 `status: ready`, `error: null`입니다. 준비됨 자체가 음성 존재를 뜻하지는 않습니다.
화면 위 연결 상태 표시는 실시간 알림 웹소켓 기준이며 HLS 재생 여부와 별개입니다.

### 재생 metadata API 확인 (백엔드)

- HLS 목록에 있는 TS 파일명으로 `GET /api/stations/{station_id}/stream/state?fragment={TS 파일명}`을 호출합니다. 서버의 최신 인코딩 대상이 아닌 해당 조각의 원본 metadata를 반환합니다.
- 원본 음원은 `segment`, 빈 큐의 음악은 `fallback`, 무음 설정은 `silence`, 미등록·만료된 조각은 `unavailable` 상태인지 확인합니다.
- 화면 표시와 재생 위치에 따른 API 호출은 프론트엔드 담당자의 연동 작업으로 남겨 둡니다. 방송 클럭·실제 잔여 버퍼 계산은 백엔드에서 제공합니다.
- 세부 응답 및 오류는 [방송 처리 및 복구](../../docs/BACKEND_BROADCAST_RUNTIME.md)를 참고합니다. 선택 쿼리의 형식은 Swagger `/docs`에도 반영됩니다.
같은 방송의 백엔드를 다른 포트로 중복 실행하지 않습니다.

### 종료와 다음 실행

엔진 → 프론트엔드 → 백엔드 터미널 순서로 Ctrl+C를 누릅니다.
저장소 루트에서 `docker compose stop redis`로 Redis를 중지한 뒤 Docker Desktop을 종료합니다.
Redis에 남은 큐는 다음 실행 때 처리될 수 있습니다.
다음 테스트에서는 패키지 설치를 반복하지 않고 1~4번을 진행합니다.
`$env:...` 설정은 해당 터미널에만 적용되므로 새 터미널에서는 다시 입력합니다.


## 방송 상태·복구와 통합 테스트

설정, 버퍼 계산, 서버 시간 기준 PLAYED, 폴백과 재시작 정책은
[방송 처리 및 복구](../../docs/BACKEND_BROADCAST_RUNTIME.md)를 참고합니다.

저장소 루트 PowerShell에서 Docker Desktop을 실행한 후:

```powershell
docker compose up -d redis
./apps/backend/scripts/test.ps1 -Integration -FFmpeg "ffmpeg"
```

FFmpeg가 PATH에 없으면 `-FFmpeg`에 ffmpeg.exe 절대 경로를 넣습니다.
스크립트 실행 정책으로 차단되면 아래 명령을 사용합니다. 시스템 정책을 변경하지 않습니다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./apps/backend/scripts/test.ps1 -Integration -FFmpeg "ffmpeg"
```

최초 통합 테스트 전에는 `.\apps\backend\.venv\Scripts\python.exe -m pip install -e "apps/engine[redis]"`를
저장소 루트에서 실행해야 합니다. 실제 TTS 청취 테스트는 위의 `tts` 설치 절차를 따릅니다.
테스트는 고유 스테이션과 임시 서버·파일을 사용하며 해당 테스트 데이터만 정리합니다.
실행 중인 Redis는 종료하지 않습니다. 외부 LLM·TTS API는 호출하지 않습니다.
HTTP 스트림을 실제 FFmpeg로 디코딩하지만 스피커에서 들리는지는 사용자가 별도로 확인합니다.

## 방송 종료·자동 정리

방송 소유자로 로그인해 청취 화면(`/listen`) 오른쪽 위 **방송 종료·정리**를 누르고 확인합니다.
다른 청취자에게는 이 버튼이 표시되지 않습니다. 종료 요청 후에는 새 신청곡·채팅 접수를 막고,
엔진 종료 확인과 정리를 마치면 **방송이 종료되었습니다**로 바뀝니다. 이후 메인 화면에서 새 방송을 만듭니다.

자연 종료는 백엔드가 엔진 상태를 5초마다 조회해 3회 연속 방송이 없음을 확인하고,
남은 송출 음원과 서버 방송 시간표상 재생이 끝나면 자동 정리합니다. 엔진 REST가 응답하지 않으면
실행 중인 방송을 잘못 정리하지 않도록 대기합니다. 백엔드 `--workers 1`이 필요합니다.

정리는 현재 방송의 대기열을 비우고 송출을 멈추는 기능입니다. 원본 음원·다시듣기·이력은 삭제하지 않고,
Redis 통신 스트림과 대기열도 방송별 아카이브로 남깁니다. 디스크 공간 회수 기능은 아닙니다.
상태와 API 상세는 [방송 생성·종료 문서](../../docs/BACKEND_STATION_CREATION.md)를 참고합니다.
