# onAIr 프론트엔드 (`apps/frontend`)

Vite, React 19, TypeScript, Tailwind CSS v4로 만든 웹 화면입니다. 서버 상태는 TanStack Query, 웹소켓 연결 상태는 Zustand, 방송 재생은 hls.js를 씁니다.

## 실행

Node.js 20(저장소 루트의 `.nvmrc`)을 씁니다.

```bash
cd apps/frontend
npm ci
cp .env.example .env   # PowerShell: Copy-Item .env.example .env
npm run dev
```

http://127.0.0.1:18080 에서 엽니다. 포트가 사용 중이면 다른 번호로 옮기지 않고 멈춥니다.

| 환경변수 | 설명 |
| --- | --- |
| `VITE_API_BASE_URL` | 백엔드 주소. 웹소켓 주소도 여기서 만듭니다. 비우면 지금 열린 주소로 요청합니다(운영) |
| `VITE_HLS_URL` | HLS 주소를 따로 쓸 때만 넣습니다. 비우면 백엔드의 방송 상태가 주는 주소를 씁니다 |
| `VITE_DEMO_MODE` | `1`이면 로그인 화면에 닉네임·어드민 참가 버튼이 보입니다 |

값은 빌드할 때 들어가므로 바꾼 뒤에는 개발 서버를 다시 켜거나 다시 빌드합니다.

## 화면

| 경로 | 화면 |
| --- | --- |
| `/login`, `/signup` | 로그인(첫 화면), 회원가입 |
| `/main` | 진행 중인 방송 목록, 방송 만들기 |
| `/listen/:stationId` | 청취: 재생, 채팅, 사연, 신청곡, 곡 넘기기, 자막, DJ 정보 |
| `/board` | 게시판 |
| `/mypage`, `/mypage/:tab` | 알림, 내 글, 내 DJ, 다시듣기 |
| `/settings` | 계정과 재생·자막 설정 |
| `/test` | 어드민 전용: 코너·페르소나·형식 전환, 엔진 로그 |

## 폴더

```
src/
├── app/        라우터, 사이드바, 공용 아이콘
├── routes/     화면별 컴포넌트 (auth, main, listen, station-create, board, mypage, settings, test)
├── player/     라이브·다시듣기 재생 훅
├── realtime/   방송 알림 웹소켓 클라이언트와 연결 상태
└── shared/     REST 호출, 타입, 로그인 토큰, 설정
```

방송 만들기는 `routes/station-create/client.ts`가 맡습니다. 화면의 camelCase 값을 백엔드의 snake_case로 바꾸고, 같은 내용을 다시 보낼 때는 같은 `Idempotency-Key`를 씁니다. API는 [방송 생성 문서](../../docs/BACKEND_STATION_CREATION.md)를, 웹소켓과 자막은 [방송 처리 문서](../../docs/BACKEND_BROADCAST_RUNTIME.md)를 봅니다.

## 검사

```bash
npm run lint
npm run typecheck
npm run build
node --test scripts/*.test.mjs
```
