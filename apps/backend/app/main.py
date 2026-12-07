"""HTTP application and live HLS file serving."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from .api import BroadcastState, router
from .account import router as account_router
from .auth import router as auth_router
from .board import router as board_router
from .notifications import router as notifications_router
from .stations import router as stations_router
from .replays import router as replays_router
from .music import router as music_router, search_router as track_search_router
from .test_controls import router as test_controls_router
from .votes import router as votes_router
from .realtime import router as realtime_router
from .skips import router as skips_router
from .personas import router as personas_router
from .config import Settings, load_settings
from .redis_connection import redis_health, redis_lifespan
from .station_runtime import ensure_runtimes
from fastapi import Request, HTTPException
from fastapi.responses import FileResponse, Response
import re
import time


async def hls_file(station_id: str, filename: str, request: Request):
    settings = request.app.state.settings
    station = ensure_runtimes(request.app.state).get(station_id)
    if not settings.hls_enabled or station is None:
        raise HTTPException(404, "Station not found")
    # 플레이어는 소리를 이어 가려면 몇 초마다 재생 목록과 조각을 받아야 한다. 휴대폰 화면이 꺼져 있어도
    # 소리가 나는 동안은 계속 오므로, 탭의 하트비트(presence)보다 이 요청이 '듣고 있다'는 확실한 신호다
    station.last_listened = time.time()
    publisher = station.hls
    if filename == "index.m3u8":
        if not publisher.ready:
            raise HTTPException(503, "Stream warming up", headers={"Retry-After": "2"})
        media_type = "application/vnd.apple.mpegurl"
        cache = "no-store"
    elif re.fullmatch(r"[a-f0-9]{32}_[a-f0-9]{32}_[0-9]+\.ts", filename):
        media_type, cache = "video/mp2t", "public, max-age=60"
    else:
        raise HTTPException(404, "HLS file not found")
    path = publisher.directory / filename
    if not path.is_file():
        raise HTTPException(404, "HLS file not found")
    if filename == 'index.m3u8':
        # This tiny live file is replaced frequently. Snapshot it before yielding
        # so Content-Length and body always describe the same playlist version.
        return Response(path.read_bytes(), media_type=media_type, headers={'Cache-Control': cache})
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache})


async def vod_file(station_id: str, session_id: str, filename: str, request: Request):
    settings = request.app.state.settings
    station = ensure_runtimes(request.app.state).get(station_id)
    if not settings.hls_enabled or station is None:
        raise HTTPException(404, "Station not found")
    publisher = station.hls
    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise HTTPException(404, "Replay not found")
    if filename == "index.m3u8":
        media_type, cache = "application/vnd.apple.mpegurl", "no-store"
    elif re.fullmatch(r"[a-f0-9]{32}_[a-f0-9]{32}_[0-9]+\.ts", filename):
        media_type, cache = "video/mp2t", "public, max-age=31536000, immutable"
    else:
        raise HTTPException(404, "VOD file not found")
    path = publisher.directory / "vod" / session_id / filename
    if not path.is_file():
        raise HTTPException(404, "VOD file not found")
    if filename == 'index.m3u8':
        # 세션이 아직 라이브인 동안은 계속 커지는 파일이라 라이브 플레이리스트처럼 스냅샷으로 응답.
        return Response(path.read_bytes(), media_type=media_type, headers={'Cache-Control': cache})
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache})


def create_app(settings: Settings | None = None) -> FastAPI:
    application = FastAPI(title="onAIr backend", version="0.1.0", lifespan=redis_lifespan)
    application.state.settings = settings or load_settings()
    application.state.broadcast = BroadcastState()
    application.add_middleware(CORSMiddleware, allow_origins=["*"],
                               allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],  # PATCH: 내 DJ 고치기 (#437)
                               allow_headers=["Content-Type", "Idempotency-Key", "Authorization"])
    # 운영에서는 Caddy가 /api, /hls, /ws, /health 앞부분만 이 앱으로 넘긴다.
    # 새 앞부분의 경로를 만들면 deploy/Caddyfile에도 추가한다 (deploy/README.md)
    application.include_router(router)
    application.include_router(auth_router)
    application.include_router(account_router)
    application.include_router(board_router)
    application.include_router(notifications_router)
    application.include_router(stations_router)
    application.include_router(replays_router)
    application.include_router(music_router)
    application.include_router(track_search_router)
    application.include_router(test_controls_router)
    application.include_router(votes_router)
    application.include_router(realtime_router)
    application.include_router(skips_router)
    application.include_router(personas_router)
    application.add_api_route("/hls/{station_id}/{filename}", hls_file, methods=["GET"])
    application.add_api_route("/hls/{station_id}/vod/{session_id}/{filename}", vod_file, methods=["GET"])
    application.add_api_route("/health", health, methods=["GET"])
    application.add_api_route("/health/redis", redis_health, methods=["GET"],
                              responses={503: {"description": "Redis unavailable"}})
    return application


async def health() -> dict[str, bool | str]:
    """Process liveness only; Redis readiness is checked separately."""
    return {"ok": True, "service": "onAIr backend"}


app = create_app()
