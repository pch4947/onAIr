# onAIr

AI DJ가 진행하는 라이브 라디오입니다. 호스트가 DJ를 만들면 AI가 대본과 음성을 만들어 방송하고, 청취자는 같은 방송을 함께 들으며 채팅·사연·신청곡으로 참여합니다.

**https://onair-radio.live** · 26-2 캡스톤 프로젝트

![청취 화면: DJ가 청취자의 채팅을 읽고 있고, 오른쪽에 채팅과 신청곡이 보인다](docs/images/listen.png)

## 주요 기능

- **DJ 만들기**: 말투, 목소리, 분위기를 고르면 AI가 DJ 초안을 만들어 줍니다.
- **청취자 참여**: DJ가 채팅과 사연을 골라 방송에서 읽고 답합니다.
- **음악**: 청취자가 곡을 신청하고, 신청이 없으면 DJ가 방송 분위기에 맞는 곡을 고릅니다.
- **곡 넘기기**: 듣는 사람의 절반 이상이 누르면 다음으로 넘어갑니다.
- **자막과 다시듣기**: DJ의 말을 자막으로 보고, 끝난 방송을 다시 들을 수 있습니다.

## 구성

```
프론트엔드 ── REST · 웹소켓 · HLS ──> 백엔드 ── Redis Streams · REST ──> 엔진 ──> LLM · TTS
                                       │
                                       └── Lavalink (YouTube 음원)
```

| 경로 | 내용 | 안내 |
| --- | --- | --- |
| `apps/frontend` | 청취·방송 만들기·게시판 화면 (Vite, React 19, TypeScript, Tailwind CSS v4) | [README](apps/frontend/README.md) |
| `apps/backend` | API, 방송 대기열, FFmpeg HLS 송출, 신청곡 (Python 3.12, FastAPI, Redis) | [README](apps/backend/README.md) |
| `apps/engine` | 편성, 대본·음성 생성, 안전 검사 (Python 3.12, asyncio) | [README](apps/engine/README.md) |
| `packages/onair_schema` | 백엔드와 엔진이 같이 쓰는 스키마 | [README](packages/README.md) |
| `deploy`, `deploy.sh` | VM 배포 스크립트, systemd, Caddy | [README](deploy/README.md) |
| `infra/lavalink` | Lavalink 설정 예시와 서비스 파일 | [운영 가이드](docs/BACKEND_LAVALINK.md) |
| `docs` | 설계와 계약 문서 | [아래 목록](#문서) |

## 로컬 실행

필요한 것: Python 3.12 이상, Node.js 20(`.nvmrc`), Docker, FFmpeg. 신청곡과 DJ 선곡까지 쓰려면 Lavalink도 필요합니다.

1. 저장소 루트에서 Redis를 켭니다: `docker compose up -d redis`
2. [백엔드](apps/backend/README.md#실행), [엔진](apps/engine/README.md#시작하기), [프론트엔드](apps/frontend/README.md#실행)를 각각 실행합니다.

API 키 없이 흐름만 볼 때는 엔진을 더미 LLM·TTS로 실행합니다. 더미 TTS는 무음입니다.

### 기본 포트

| 서비스 | 주소 / 포트 |
| --- | --- |
| 백엔드 REST·웹소켓·HLS | `http://127.0.0.1:3000` |
| 프론트엔드 개발 서버 | `http://127.0.0.1:18080` |
| 엔진 REST | `http://127.0.0.1:8100` |
| Lavalink (로컬 실행 또는 SSH 터널) | `http://127.0.0.1:2333` |
| Redis | `127.0.0.1:6379` |

각 앱의 `.env.example`을 `.env`로 복사해 씁니다. `.env`는 Git에 넣지 않습니다.
셸 환경변수(`$env:PORT` 등)와 프론트의 `.env.local`은 `.env`보다 우선하므로, 포트가 다르면 함께 확인합니다.
자동 통합 테스트는 빈 포트를 임시로 씁니다.

## 커밋 전 체크

저장소에 CI가 없어 바꾼 파트의 검사를 로컬에서 돌립니다.

| 파트 | 명령 |
| --- | --- |
| `apps/frontend` | `npm run lint`, `npm run typecheck`, `npm run build`, `node --test scripts/*.test.mjs` |
| `apps/backend` | [테스트](apps/backend/README.md#테스트) 참고 |
| `apps/engine` | `pytest`, `ruff check .` |
| `packages/onair_schema` | `pytest packages/onair_schema` (저장소 루트에서) |

브랜치, 커밋, PR 규칙은 [docs/CONVENTIONS.md](docs/CONVENTIONS.md)에 있습니다.

## 문서

| 문서 | 내용 |
| --- | --- |
| [PROJECT_PLAN](docs/PROJECT_PLAN.md) | 기획서 |
| [CORNER_DESIGN](docs/CORNER_DESIGN.md) | 코너 편성과 청취자 입력 반영 설계 |
| [ENGINE_ARCHITECTURE](docs/ENGINE_ARCHITECTURE.md) | 엔진 구조 |
| [ENGINE_REDIS_CONTRACT](docs/ENGINE_REDIS_CONTRACT.md) | 엔진과 백엔드 사이의 이벤트·REST 계약 |
| [persona](docs/persona.md), [context-memory](docs/context-memory.md) | DJ 페르소나와 방송 기억 설계 |
| [ENGINE_TUNING](docs/ENGINE_TUNING.md), [ENGINE_TUNING_LOG](docs/ENGINE_TUNING_LOG.md) | 엔진 튜닝 절차와 실험 기록 |
| [BACKEND_STATION_CREATION](docs/BACKEND_STATION_CREATION.md) | 방송 생성과 종료, 내 DJ |
| [BACKEND_MULTI_STATION](docs/BACKEND_MULTI_STATION.md) | 다중 방송 구조와 용량 측정 |
| [BACKEND_BROADCAST_RUNTIME](docs/BACKEND_BROADCAST_RUNTIME.md) | 송출, 웹소켓 알림, 자막, 장애 복구 |
| [BACKEND_TRACK_EVENTS](docs/BACKEND_TRACK_EVENTS.md) | 곡 이벤트, 곡 소개, DJ 선곡 |
| [BACKEND_LAVALINK](docs/BACKEND_LAVALINK.md) | YouTube 음원 받기 운영 |
| [DEMO_SCENARIO](docs/DEMO_SCENARIO.md) | 발표 데모 진행 순서 |
