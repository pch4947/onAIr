"""Redis-backed listener requests and prototype broadcast scheduling API."""

from datetime import datetime, timezone
from typing import Annotated, Literal
import asyncio
import json
import time

from fastapi import APIRouter, Body, Depends, Request, HTTPException, Query, Response, Header
from redis.exceptions import RedisError
from pydantic import BaseModel, Field, model_validator

from .auth import get_current_user
from .station_runtime import StationRuntime, default_runtime, station_runtime
from .votes import current_vote, public_vote
from .scheduler import decide_next_segment
from .requests import IdempotencyConflict

router = APIRouter(prefix="/api")


def current_station(request) -> StationRuntime:
    """경로의 방송 ID로 채널을 찾는다(없으면 404). 방송 ID 없는 옛 경로는 다중 방송 7단계에서 지웠고,
    경로 밖에서 직접 부르는 경우(테스트, /scheduler/tick)만 기본 채널을 쓴다."""
    station_id = getattr(request, 'path_params', {}).get('station_id')
    return default_runtime(request.app) if station_id is None else station_runtime(request, station_id)

PRESENCE_WINDOW_SECONDS = 30


class PresenceStore:
    """하트비트를 보낸 clientId를 ZSET에 시각순으로 저장; 윈도우보다 오래된 건 조회 시 정리한다."""

    def __init__(self, redis, station_id):
        self.redis = redis
        self.key = f"backend:{station_id}:presence"

    async def heartbeat(self, client_id: str, now: float) -> None:
        await self.redis.zadd(self.key, {client_id: now})

    async def count(self, now: float) -> int:
        await self.redis.zremrangebyscore(self.key, 0, now - PRESENCE_WINDOW_SECONDS)
        return await self.redis.zcard(self.key)


class PresenceInput(BaseModel):
    clientId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@router.get('/stations/{station_id}/requests/{request_id}/history')
async def request_history(request_id: str, request: Request,
                          offset: Annotated[int, Query(ge=0)] = 0,
                          limit: Annotated[int, Query(ge=1, le=200)] = 100):
    """State transitions observed by the backend; missing engine stages are not invented."""
    station = current_station(request)
    try:
        async with asyncio.timeout(3):
            prefix = station.engine_consumer.prefix
            entries = await request.app.state.redis.lrange(prefix + ':request-history:' + request_id,
                                                           offset, offset + limit - 1)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    return {'request_id': request_id, 'history': [json.loads(entry) for entry in entries]}


@router.get('/stations/{station_id}/broadcast/segments/{segment_id}/state')
async def segment_state(segment_id: str, request: Request):
    station = current_station(request)
    try:
        async with asyncio.timeout(3):
            raw = await request.app.state.redis.hget(
                station.engine_consumer.prefix + ':segment-states', segment_id)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    if raw is None:
        raise HTTPException(404, 'Segment state not received')
    return json.loads(raw)


@router.get("/stations/{station_id}/broadcast/queue")
async def broadcast_queue(request: Request):
    """Development visibility: queued source audio, not published/playable HLS."""
    station = current_station(request)
    prefix = station.engine_consumer.prefix
    try:
        async with asyncio.timeout(3):
            ids = await request.app.state.redis.lrange(prefix + ":queue", 0, 99)
            items = await request.app.state.redis.hmget(prefix + ":segments", ids) if ids else []
            count = await request.app.state.redis.llen(prefix + ":queue")
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Redis unavailable") from None
    # 로그인 없이 열린 경로라 대본(#435)은 뺀다 — 아직 방송되지 않은 멘트의 대본이 미리 보이면 안 된다
    return {"station_id": station.station_id, "count": count,
            "segments": [{key: value for key, value in json.loads(item).items() if key != 'text'}
                         for item in items if item]}


@router.get("/stations/{station_id}/requests/{request_id}/state")
async def engine_request_state(request_id: str, request: Request):
    station = current_station(request)
    try:
        async with asyncio.timeout(3):
            entry = await station.requests.get(request_id)
            # Preserve lookup of legacy engine-only requests that have no registration record.
            raw = None if entry else await request.app.state.redis.hget(
                station.engine_consumer.prefix + ":request-states", request_id)
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Redis unavailable") from None
    if entry:
        return {"request_id": entry["id"], "state": entry["status"]}
    if raw is None:
        raise HTTPException(404, "Request state not received")
    return json.loads(raw)
# 사연 보내기 글자 수 (#401). 200자를 넘는 사연은 엔진이 첫 한두 문장만 그대로 읽고 나머지는 간추린다
MESSAGE_MAX_LENGTH = 1000
Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]
PositiveSeconds = Annotated[float, Field(ge=1, allow_inf_nan=False)]


class ListenerInput(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    listenerName: str | None = Field(default=None, min_length=1, max_length=50)
    kind: Literal["story", "chat", "message"] = "story"
    trackTitle: str | None = Field(default=None, min_length=1, max_length=200)
    trackArtist: str | None = Field(default=None, min_length=1, max_length=200)
    trackThumbnailUrl: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def limit_message_length(self):
        if self.kind == "message" and len(self.prompt) > MESSAGE_MAX_LENGTH:
            raise ValueError(f"message must be at most {MESSAGE_MAX_LENGTH} characters")
        return self


class TickInput(BaseModel):
    bufferSeconds: Seconds | None = None
    estimatedGenerationSeconds: Seconds = 30
    bufferTargetSeconds: PositiveSeconds | None = None
    responseWindowSeconds: PositiveSeconds | None = None


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class BroadcastState:
    def __init__(self):
        self.stream = {"status": "bootstrapping", "bufferSeconds": 0,
                       "currentSegment": None, "updatedAt": timestamp()}

    def snapshot(self):
        return {"stream": self.stream}


async def request_metrics(station, required=False):
    try:
        async with asyncio.timeout(3):
            return await station.requests.metrics()
    except (RedisError, TimeoutError):
        if required:
            raise HTTPException(503, "Redis unavailable") from None
        # HLS status stays readable during Redis failure; unknown is not zero.
        return {"pendingRequestCount": None, "oldestRequestAgeSeconds": None,
                "requestStatsAvailable": False}


async def viewer_count(station):
    try:
        async with asyncio.timeout(3):
            return await station.presence.count(time.time())
    except (RedisError, TimeoutError):
        # Unknown, not zero — same convention as request_metrics above.
        return None


async def station_summary(request: Request, station) -> tuple[str, str | None, str | None]:
    try:
        async with asyncio.timeout(3):
            raw = await request.app.state.redis.get(f'backend:{station.station_id}:station')
    except (RedisError, TimeoutError):
        return 'unknown', None, None
    if not raw:
        return 'idle', None, None
    record = json.loads(raw)
    config = record.get('config') or {}
    # 방 생성 때 형식을 고르지 않으면 config에 format이 빠지고 엔진은 talk로 방송한다.
    # DJ 이름은 방송 중 페르소나 전환으로 바뀔 수 있어 매번 기록에서 읽는다.
    return record['status'], config.get('format', 'talk'), (config.get('persona') or {}).get('dj_name')


def public_dj(persona: dict) -> dict:
    """청취자에게 보여 줄 DJ 정보 (#353). 고른 필드만 싣는다 — 금지 사항·대본 예시·persona_id는 DJ 운영용이다."""
    style = persona.get('style') or {}
    return {
        'name': persona['dj_name'],
        'concept': persona.get('concept'),
        'tone': persona.get('tone'),
        'style': {key: style.get(key) for key in ('formality', 'energy', 'humor')},
        'musicTaste': list(persona.get('music_taste') or []),
        'signaturePhrases': list(persona.get('signature_phrases') or []),
        'voice': persona.get('voice'),
    }


@router.get('/stations/{station_id}/dj', dependencies=[Depends(get_current_user)])
async def station_dj(request: Request, response: Response):
    """청취 화면의 DJ 정보 창 (#353). 방송 중 페르소나 전환으로 바뀔 수 있어 매번 기록에서 읽는다."""
    station = current_station(request)
    response.headers['Cache-Control'] = 'no-store'
    try:
        async with asyncio.timeout(3):
            raw = await request.app.state.redis.get(f'backend:{station.station_id}:station')
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    config = (json.loads(raw).get('config') or {}) if raw else {}
    persona = config.get('persona') or {}
    if not persona.get('dj_name'):
        raise HTTPException(404, 'DJ not found')
    return {'dj': public_dj(persona), 'format': config.get('format', 'talk'), 'topic': config.get('topic')}


async def vote_summary(request: Request, station) -> dict | None:
    try:
        async with asyncio.timeout(3):
            now = time.time()
            vote = await current_vote(request.app.state.redis, station.station_id, now)
    except (RedisError, TimeoutError):
        return None
    return public_vote(vote, now) if vote else None


async def current_corner(request: Request, station) -> dict | None:
    try:
        async with asyncio.timeout(3):
            raw = await request.app.state.redis.get(f'backend:{station.station_id}:current-corner')
    except (RedisError, TimeoutError):
        return None
    return json.loads(raw) if raw else None


@router.post("/stations/{station_id}/presence", status_code=204)
async def presence_heartbeat(station_id: str, body: PresenceInput, request: Request):
    station = station_runtime(request, station_id)
    try:
        async with asyncio.timeout(3):
            await station.presence.heartbeat(body.clientId, time.time())
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Redis unavailable") from None


@router.get("/stations/{station_id}/captions")
async def captions(request: Request, response: Response):
    """청취 화면 자막 (#435) — 최근에 송출을 시작한 멘트의 대본. startedAt은 그 멘트 첫 조각의 HLS PROGRAM-DATE-TIME
    (Unix 초)이라 화면은 자기 재생 위치와 견줘 지금 문장을 고른다. 송출 지연(약 5초)만큼 소리보다 먼저 받는다."""
    station = current_station(request)
    response.headers["Cache-Control"] = "no-store"
    hls = station.hls if request.app.state.settings.hls_enabled else None
    return {"captions": hls.recent_captions() if hls is not None else []}


@router.get("/stations/{station_id}/stream/state")
async def stream_state(request: Request, response: Response,
                       fragment: Annotated[str | None, Query(max_length=128,
                           pattern=r"^[a-f0-9]{32}_[a-f0-9]{32}_[0-9]+\.ts$")] = None):
    station = current_station(request)
    response.headers["Cache-Control"] = "no-store"
    result = request.app.state.broadcast.snapshot()
    result["stationId"] = station.station_id
    # 둘 다 Redis 호출이라 순차 await하면 각자의 연결 타임아웃이 합산돼 버림; 동시에 실행.
    viewers, metrics, (status, station_format, dj_name), corner, vote = await asyncio.gather(
        viewer_count(station), request_metrics(station), station_summary(request, station),
        current_corner(request, station), vote_summary(request, station))
    result['stationStatus'] = status
    result['stationFormat'] = station_format
    result['djName'] = dj_name
    result['currentCorner'] = corner if status in ('started', 'draining') else None
    # 지금 투표(표 수는 닫힌 뒤에만). 내가 고른 선택지는 로그인 경로 /votes/current에서
    result['currentVote'] = vote if status in ('started', 'draining') else None
    result["viewerCount"] = viewers
    result.update(metrics)
    hls = station.hls
    if request.app.state.settings.hls_enabled:
        result["stream"] = {**result["stream"], "status": "ready" if hls.ready else "bootstrapping",
                            "currentSegment": None, "updatedAt": timestamp(),
                            "hlsUrl": f"/hls/{station.station_id}/index.m3u8",
                            "sessionId": hls.session, "error": hls.error}
        result['stream'].update(hls.buffer_snapshot())
        result['stream']['error'] = hls.error or hls.redis_error
    if fragment is not None:
        playback = hls.playback_metadata(fragment) if request.app.state.settings.hls_enabled else {
            "fragment": fragment, "status": "unavailable", "segment": None}
        result["stream"] = {**result["stream"], "currentSegment": playback["segment"], "playback": playback}
    if result['stationStatus'] in ('ended', 'cleaning', 'stopping', 'rejected'):
        result['stream'] = {**result['stream'], 'status': 'bootstrapping', 'hlsUrl': None, 'currentSegment': None}
    return result


def public_request(entry: dict, user: dict) -> dict:
    """Listeners learn only whether an entry is their own, so an anonymous one stays anonymous."""
    return {key: value for key, value in entry.items() if key != "listenerId"} | {
        "mine": entry["listenerId"] == user["id"]}


@router.get("/stations/{station_id}/requests")
async def list_requests(request: Request, user: Annotated[dict, Depends(get_current_user)]):
    station = current_station(request)
    try:
        async with asyncio.timeout(3):
            entries = await station.requests.list()
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Redis unavailable") from None
    return {"requests": [public_request(entry, user) for entry in entries]}


@router.post("/stations/{station_id}/requests", status_code=202)
async def create_request(body: ListenerInput, request: Request,
                         user: Annotated[dict, Depends(get_current_user)],
                         idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128,
                             pattern=r"^[A-Za-z0-9._:-]+$")] = None):
    """Persist a request and enqueue request.arrived together; 202 is not engine completion.

    The listener comes from the token, never the body. Omitting listenerName stays anonymous on air.
    """
    station = current_station(request)
    try:
        async with asyncio.timeout(3):
            entry = await station.requests.create(
                body.prompt, user["id"], body.kind, idempotency_key,
                listener_name=user["name"] if body.listenerName else None, track_title=body.trackTitle,
                track_artist=body.trackArtist, track_thumbnail_url=body.trackThumbnailUrl)
    except IdempotencyConflict:
        raise HTTPException(409, "Idempotency-Key already used with different input") from None
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Redis unavailable; retry with the same Idempotency-Key") from None
    station.notify()
    return {"request": public_request(entry, user)}


@router.post("/scheduler/tick")
async def tick(request: Request, body: TickInput = Body(default_factory=TickInput)):
    # 디버그용. 기본 채널만 본다
    state = request.app.state.broadcast
    settings = request.app.state.settings
    station = default_runtime(request.app)
    metrics = await request_metrics(station, required=True)
    buffer = (station.hls.buffer_snapshot()['bufferSeconds'] if settings.hls_enabled
              else state.stream['bufferSeconds']) if body.bufferSeconds is None else body.bufferSeconds
    decision = decide_next_segment(
        buffer_seconds=buffer, estimated_generation_seconds=body.estimatedGenerationSeconds,
        oldest_request_age_seconds=metrics["oldestRequestAgeSeconds"],
        pending_request_count=metrics["pendingRequestCount"],
        buffer_target_seconds=body.bufferTargetSeconds or settings.buffer_target_seconds,
        response_window_seconds=body.responseWindowSeconds or settings.response_window_seconds,
    )
    state.stream = {**state.stream, "status": "ready" if decision["action"] == "idle" else "planning",
                    "bufferSeconds": buffer, "updatedAt": timestamp()}
    return {"decision": decision, **state.snapshot(), **metrics}
