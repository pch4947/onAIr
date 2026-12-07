"""Broadcast creation on a free channel (members, admins and, while auth.GUESTS_CAN_BROADCAST, guests; one live broadcast each) and engine REST bridge."""
import asyncio
import hashlib
import json
import logging
import time
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from onair_schema import Persona, PersonaForm, StationCreated
from onair_schema.persona import text
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from redis.exceptions import RedisError

from .auth import get_broadcast_host, get_current_user
from .personas import PRESET_ID, shelf
from .station_runtime import creation_lock, ensure_runtimes, station_runtime

router = APIRouter(prefix='/api')
log = logging.getLogger(__name__)
User = Annotated[dict, Depends(get_current_user)]
Host = Annotated[dict, Depends(get_broadcast_host)]

CREATE = """
local kinds = {'string', 'hash', 'stream'}
for i=1,3 do
 local t = redis.call('TYPE', KEYS[i]).ok
 if t ~= 'none' and t ~= kinds[i] then return redis.error_reply('Unexpected station key type') end
end
local old = redis.call('GET', KEYS[1])
if old then
 local s = cjson.decode(old)
 if s.owner_id == ARGV[1] and s.retry_key == ARGV[2] and s.fingerprint == ARGV[3] then return old end
 if s.status ~= 'ended' then return '' end
end
redis.call('HSET', KEYS[2], ARGV[4], ARGV[5])
-- 첫 노래가 있으면 음원을 받은 뒤 RELEASE가 station.created를 보낸다
if ARGV[11] == '1' then
 redis.call('SET', KEYS[1], ARGV[6])
 return ARGV[6]
end
local control_id = redis.call('XADD', KEYS[3], '*', 'type', 'station.created', 'contract_version', '1',
 'event_id', ARGV[7], 'station_id', ARGV[8], 'at', ARGV[9], 'payload', ARGV[10])
-- Preserve empty JSON arrays in persona; Redis cjson would turn them into objects.
local encoded = string.sub(ARGV[6], 1, -2) .. ', "control_id":' .. cjson.encode(control_id) .. '}'
redis.call('SET', KEYS[1], encoded)
return encoded
"""

# 첫 노래 준비가 끝난 방의 station.created를 보낸다. 그 사이 기록이 바뀌었으면(종료 등) 보내지 않는다.
RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return '' end
local control_id = redis.call('XADD', KEYS[2], '*', 'type', 'station.created', 'contract_version', '1',
 'event_id', ARGV[3], 'station_id', ARGV[4], 'at', ARGV[5], 'payload', ARGV[6])
local encoded = string.sub(ARGV[2], 1, -2) .. ', "control_id":' .. cjson.encode(control_id) .. '}'
redis.call('SET', KEYS[1], encoded)
return encoded
"""

RESULT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local s = cjson.decode(raw)
if s.status ~= 'preparing' or tonumber(ARGV[1]) < s.created_at then return 0 end
if raw ~= ARGV[4] then return 0 end
redis.call('SET', KEYS[1], ARGV[5])
return 1
"""


StationFormat = Literal['music', 'talk', 'news']
TalkCorner = Literal['story_corner', 'text_corner', 'topic_talk', 'dj_vs_listeners']
NewsSection = Literal['general', 'economy', 'it', 'sports', 'culture']


# 폐지한 형식·코너 (#404, 2026-12-01). 새로 만들거나 바꿀 때만 막는다 — 값은 StationFormat·TalkCorner에 남겨
# 이미 떠 있는 뉴스 방과 지난 기록은 그대로 읽힌다. 되살리려면 여기서 빼고 프론트 선택지와 엔진 설정(emit_votes)을 되돌린다
RETIRED_FORMATS = frozenset({'news'})
RETIRED_CORNERS = frozenset({'dj_vs_listeners'})


def check_format_options(station_format, corners, news_sections):
    """corners는 talk에만, news_sections는 news에만, 중복 없이 — 방 생성과 방송 중 형식 전환이 같은 규칙을 쓴다."""
    if station_format in RETIRED_FORMATS:
        raise ValueError(f'{station_format} format is retired')
    if retired := RETIRED_CORNERS.intersection(corners or ()):
        raise ValueError(f'{", ".join(sorted(retired))} corner is retired')
    for name, values, expected in (('corners', corners, 'talk'), ('news_sections', news_sections, 'news')):
        if values is not None:
            if station_format != expected:
                raise ValueError(f'{name} is only valid for {expected}')
            if len(set(values)) != len(values):
                raise ValueError(f'{name} must not contain duplicates')


class StationInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    broadcast_minutes: int = Field(ge=30, le=60)
    persona: Persona
    topic: text(60) | None = None
    policy: Literal['naive_fifo'] = 'naive_fifo'
    format: StationFormat = Field(default='talk', description='M3 engine required for format selection')
    corners: list[TalkCorner] | None = Field(
        default=None, min_length=2, max_length=3, description='Talk format only; omitted uses engine defaults')
    news_sections: list[NewsSection] | None = Field(
        default=None, min_length=2, max_length=3, description='News format only; omitted uses engine defaults')
    intensity: Literal['low', 'mid', 'high'] = Field(default='mid', description='Ignored by the engine for news')
    first_song_url: str | None = Field(default=None, max_length=2048,
                                       description='YouTube link played without introduction at broadcast start')
    # 어드민 테스트 화면의 방송 (#306). 홈 목록·내 방송·1인 1방송 제한에서 빠지고 엔진에는 보내지 않는다
    test: bool = Field(default=False, description='Admin test-page broadcast; hidden from listings')
    # 내 DJ로 시작한 방송 (#437). 엔진에는 보내지 않고, 방송 전에 수정한 내용을 그 DJ에 반영하는 데만 쓴다
    preset_id: str | None = Field(default=None, pattern=PRESET_ID,
                                  description='Saved DJ this broadcast starts from (GET /api/me/personas)')

    @field_validator('first_song_url')
    @classmethod
    def validate_first_song_url(cls, value):
        if value is None:
            return None
        from .music import youtube_id  # music imports this module
        youtube_id(value)
        return value

    @model_validator(mode='after')
    def validate_format_options(self):
        check_format_options(self.format, self.corners, self.news_sections)
        return self

    def format_options(self):
        names = {'format', 'corners', 'news_sections', 'intensity'}
        if not self.model_fields_set & names:
            return {}
        return self.model_dump(include=names)

    def legacy_fields(self):
        return self.model_dump(exclude={'format', 'corners', 'news_sections', 'intensity', 'first_song_url', 'test',
                                        'preset_id'})


class DraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    form: PersonaForm
    count: int = Field(default=3, ge=1, le=5)


class CheckInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    persona: Persona


def station_fingerprint(body):
    # Preserve fingerprints and wire shape for clients that omit M3 fields.
    fields = body.legacy_fields() | body.format_options()
    if body.first_song_url:
        fields['first_song_url'] = body.first_song_url
    if body.test:
        fields['test'] = True
    if body.preset_id:
        fields['preset_id'] = body.preset_id
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def station_key(station_id):
    return f'backend:{station_id}:station'


class StationStore:
    def __init__(self, redis, station_id):
        self.redis, self.station_id = redis, station_id
        self.key = station_key(station_id)

    async def create(self, body, owner, retry_key):
        fingerprint = station_fingerprint(body)
        persona = body.persona.model_copy(update={'persona_id': 'psn_' + uuid4().hex})
        payload = StationCreated(**{**body.legacy_fields(), 'persona': persona}).model_dump(
            exclude={'format', 'corners', 'news_sections', 'intensity', 'experiment'}) | body.format_options()
        now = time.time()
        record = dict(station_id=self.station_id, owner_id=owner, status='preparing',
                      generation=uuid4().hex,
                      created_at=now, updated_at=now, config=payload,
                      retry_key=retry_key, fingerprint=fingerprint, engine_result=None)
        if body.first_song_url:
            record |= dict(first_song_url=body.first_song_url, first_song_status='preparing')
        if body.test:
            record['test'] = True
        raw = await self.redis.eval(CREATE, 3, self.key, f'backend:{self.station_id}:personas',
            'engine:control', owner, retry_key, fingerprint, persona.persona_id,
            persona.model_dump_json(), json.dumps(record), 'evt_' + uuid4().hex,
            self.station_id, str(now), json.dumps(payload), '1' if body.first_song_url else '0')
        if not raw:
            raise HTTPException(409, 'Configured station already exists; replay the same request and Idempotency-Key')
        return json.loads(raw)

    async def release(self, generation, first_song):
        """첫 노래 준비가 끝난(또는 실패한) 방의 station.created를 보낸다. 보냈으면 기록, 아니면 None."""
        for _ in range(5):
            raw = await self.redis.get(self.key)
            record = json.loads(raw) if raw else None
            if (not record or record.get('generation') != generation or record['status'] != 'preparing'
                    or record.get('control_id')):
                return None
            payload = dict(record['config'])
            if first_song:
                payload['first_song'] = first_song
            updated = dict(record, config=payload, first_song_status='ready' if first_song else 'failed',
                           updated_at=time.time())
            released = await self.redis.eval(RELEASE, 2, self.key, 'engine:control', raw, json.dumps(updated),
                'evt_' + uuid4().hex, self.station_id, str(time.time()), json.dumps(payload))
            if released:
                return json.loads(released)
        return None

    async def result(self, kind, payload, at):
        raw = await self.redis.get(self.key)
        if not raw:
            return
        record = json.loads(raw)
        status = 'started' if kind == 'station.started' else 'rejected'
        updated = dict(record, status=status, engine_result=payload, updated_at=at)
        # Keep persona arrays and the exact created_at used by the stop API.
        await self.redis.eval(RESULT, 1, self.key, str(at),
                              status, json.dumps(payload), raw, json.dumps(updated))


def public_station(record, request):
    # Engine started does not imply HLS ready, and fallback readiness does not imply engine started.
    hls = request.app.state.runtimes[record['station_id']].hls
    return {k: v for k, v in record.items() if k not in ('retry_key', 'fingerprint', 'owner_id', 'control_id')} | {
        'hls_ready': bool(request.app.state.settings.hls_enabled and hls.ready
                          and record['status'] not in ('stopping', 'cleaning', 'ended', 'rejected')),
        'hls_url': f'/hls/{record["station_id"]}/index.m3u8'}


CHANNELS_BUSY_RETRY_SECONDS = 30


async def channel_records(request):
    runtimes = list(ensure_runtimes(request.app.state).values())
    raws = await request.app.state.redis.mget([station_key(r.station_id) for r in runtimes])
    return [(runtime, json.loads(raw) if raw else None) for runtime, raw in zip(runtimes, raws)]


def is_test(record):
    return bool(record and record.get('test'))


def choose_channel(channels, owner, retry_key, fingerprint, test=False):
    """같은 요청을 다시 보냈으면 그 채널, 진행 중 방송이 있으면 409, 아니면 비어 있는 첫 채널.

    1인 1방송은 실제 방송과 테스트 방송을 따로 센다 (#306) — 어드민은 테스트 방송이 있어도 실제 방송을 연다.
    """
    for runtime, record in channels:
        if record and (record['owner_id'], record.get('retry_key'), record.get('fingerprint')) == (
                owner, retry_key, fingerprint):
            return runtime
    for _, record in channels:
        if record and record['owner_id'] == owner and record['status'] != 'ended' and is_test(record) == test:
            raise HTTPException(409, {'message': 'You already have a broadcast in progress',
                                      'station_id': record['station_id']})
    for runtime, record in channels:
        if not record or record['status'] == 'ended':
            return runtime
    raise HTTPException(503, 'All channels are busy',
                        headers={'Retry-After': str(CHANNELS_BUSY_RETRY_SECONDS)})


@router.post('/stations', status_code=202)
async def create_station(body: StationInput, request: Request, user: Host,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9._:-]+$')]):
    """Open a broadcast on a free channel. 202 means queued, not live. Retry with the same key.

    One broadcast per user until it ends (409 with its station_id); 503 when every channel is in use.
    """
    if body.persona.persona_id is not None:
        raise HTTPException(422, 'Submit a persona draft without persona_id; the backend assigns it')
    if body.test and user.get('kind') != 'admin':
        raise HTTPException(403, 'Test broadcasts are admin only')
    try:
        async with asyncio.timeout(3):
            # 채널 고르기부터 기록까지 한 번에 하나. 백엔드 프로세스가 하나라는 전제다
            async with creation_lock(request.app.state):
                station = choose_channel(await channel_records(request), user['id'], idempotency_key,
                                         station_fingerprint(body), body.test)
                if station.lifecycle:
                    async with station.lifecycle.lock:
                        record = await station.stations.create(body, user['id'], idempotency_key)
                else:
                    record = await station.stations.create(body, user['id'], idempotency_key)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable; retry with the same Idempotency-Key') from None
    from .first_song import ensure_first_song_task  # first_song imports this module
    ensure_first_song_task(station, record)
    # 내 DJ에 기억한다 (#437). 테스트 방송은 프리셋을 돌려 쓰므로 남기지 않는다.
    # 방송은 이미 만들어졌으니 무슨 이유로 못 남기든 응답은 그대로 202다 — 같은 키로 다시 보내도 같은 결과라 막히면 안 된다
    if not body.test:
        try:
            async with asyncio.timeout(3):
                await shelf(request).remember(user, body.persona, body.preset_id, record['generation'])
        except Exception:
            log.exception('PERSONA_REMEMBER_FAILED station=%s', record.get('station_id'))
    return {'station': public_station(record, request)}


def station_card(record, request, user, listeners):
    """방송 목록 한 칸. 소유자 ID 같은 내부 값은 싣지 않는다."""
    config = record.get('config') or {}
    persona = config.get('persona') or {}
    public = public_station(record, request)
    return {'station_id': record['station_id'], 'status': record['status'], 'dj_name': persona.get('dj_name'),
            'topic': config.get('topic'), 'format': config.get('format', 'talk'), 'hls_url': public['hls_url'],
            'hls_ready': public['hls_ready'], 'listeners': listeners, 'created_at': record['created_at'],
            'mine': record['owner_id'] == user['id']}


@router.get('/stations')
async def list_stations(request: Request, response: Response, user: User):
    """진행 중인 방송 목록 (끝난 방송, 빈 채널, 어드민 테스트 방송은 뺀다)."""
    response.headers['Cache-Control'] = 'no-store'
    now = time.time()
    try:
        async with asyncio.timeout(3):
            live = [(runtime, record) for runtime, record in await channel_records(request)
                    if record and record['status'] != 'ended' and not is_test(record)]
            counts = await asyncio.gather(*(runtime.presence.count(now) for runtime, _ in live))
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    return {'stations': [station_card(record, request, user, count)
                         for (_, record), count in zip(live, counts)]}


@router.get('/stations/mine')
async def my_station(request: Request, response: Response, user: User, test: bool = False):
    """내가 진행 중인 방송. 호스트 화면으로 돌아갈 때 쓴다. test=true면 내 테스트 방송 (테스트 화면용)."""
    response.headers['Cache-Control'] = 'no-store'
    try:
        async with asyncio.timeout(3):
            channels = await channel_records(request)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    record = next((record for _, record in channels
                   if record and record['owner_id'] == user['id'] and record['status'] != 'ended'
                   and is_test(record) == test), None)
    return {'station': public_station(record, request) if record else None}


@router.get('/stations/{station_id}')
async def get_station(station_id: str, request: Request, response: Response, user: User):
    response.headers['Cache-Control'] = 'no-store'
    station = station_runtime(request, station_id)
    try:
        async with asyncio.timeout(3):
            raw = await request.app.state.redis.get(station.stations.key)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
    if not raw or json.loads(raw)['owner_id'] != user['id']:
        raise HTTPException(404, 'Station not found')
    return {'station': public_station(json.loads(raw), request)}


class StopInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    created_at: float = Field(gt=0, allow_inf_nan=False)


@router.post('/stations/{station_id}/stop', status_code=202)
async def stop_station(station_id: str, body: StopInput, request: Request, user: User):
    """Owner-only, idempotent stop and cleanup. Keeps VOD; 202 means cleanup is pending.

    Send the created_at from the owner lookup to avoid stopping a replacement broadcast.
    """
    station = station_runtime(request, station_id)
    try:
        async with asyncio.timeout(5):
            record = await station.lifecycle.request_stop(user['id'], body.created_at)
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Cleanup unavailable; safely retry the same request') from None
    return {'station': public_station(record, request)}


async def engine_call(request, method, path, body=None, params=None):
    try:
        async with asyncio.timeout(30):
            response = await request.app.state.engine_http.request(method, path, json=body, params=params)
    except (httpx.TimeoutException, TimeoutError):
        raise HTTPException(504, 'Engine response timed out') from None
    except httpx.RequestError:
        raise HTTPException(503, 'Engine unavailable') from None
    if response.status_code == 422:
        # Preserve field-level validation errors, but never forward upstream credentials/tracebacks.
        try:
            payload = response.json()
            if isinstance(payload, dict):
                for key in ('errors', 'detail'):
                    if isinstance(payload.get(key), list):
                        return JSONResponse(status_code=422, content={key: payload[key]})
        except ValueError:
            pass
        raise HTTPException(502, 'Invalid engine validation response')
    if response.status_code == 503:
        raise HTTPException(503, 'Engine unavailable; try again shortly')
    if not response.is_success:
        raise HTTPException(502, 'Engine request failed')
    try:
        return response.json()
    except ValueError:
        raise HTTPException(502, 'Invalid engine response') from None


@router.get('/voices')
async def voices(request: Request, user: User, native_only: bool = True):
    return await engine_call(request, 'GET', '/v1/voices', params={'native_only': str(native_only).lower()})


@router.post('/personas/drafts')
async def drafts(body: DraftInput, request: Request, user: Host):
    return await engine_call(request, 'POST', '/v1/personas/drafts', body.model_dump())


@router.post('/personas/check')
async def check(body: CheckInput, request: Request, user: Host):
    return await engine_call(request, 'POST', '/v1/personas/check', body.model_dump())
