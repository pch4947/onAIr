"""청취자 투표로 지금 나오는 곡을 넘긴다 (#405, 2026-12-01 결정).

- 지금 듣는 사람(시청자 수 집계) 절반 이상(올림, 최소 1)이 누르면 넘긴다. 방장은 혼자 바로 넘긴다.
- 한 곡에 한 사람 한 표. 누른 뒤 나간 사람의 표도 그 곡에서는 남는다.
- 곡 시작 5초 뒤부터 끝나기 30초 전까지만 받는다 — 청취자가 듣는 시각(track-plan의 playing_at) 기준이다.
- 기준을 넘으면 엔진에 track.skip을 보내고, 엔진이 곡 뒤 멘트를 대기열에 올리면 곡을 끊는다.
  정해 둔 시간(ONAIR_SKIP_WAIT_SECONDS) 안에 오지 않으면 그냥 끊는다 — 엔진이 track.skip을 모르면 기록만 하고 무시한다.
- 끊기는 시험 방송의 즉시 끊기(#314)와 같은 HlsPublisher.cutting()을 쓴다.
"""
import asyncio
import json
import logging
import math
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from .auth import get_current_user
from .station_runtime import station_runtime
from .streaming.tracks import now_playing
from .test_controls import event_fields

log = logging.getLogger(__name__)
router = APIRouter(prefix='/api')
User = Annotated[dict, Depends(get_current_user)]

OPEN_AFTER_SEC = 5     # 곡 시작 뒤 이만큼 지나야 누를 수 있다 — 너무 이르면 실수다
CLOSE_BEFORE_SEC = 30  # 끝나기 이만큼 전부터는 받지 않는다 — 어차피 곧 끝난다
VOTES_TTL_SEC = 3600   # 곡 하나의 표 — 곡이 바뀌면 다른 키라 따로 지우지 않고 만료에 맡긴다
POLL_SEC = 0.5
DONE = ('PUBLISHED', 'PLAYED', 'FAILED')


def votes_key(sid, segment_id):
    return f'backend:{sid}:skip-votes:{segment_id}'


def state_key(sid):
    # 곡(segment id) → 'skipping'(엔진 멘트를 기다리며 곧 끊는다) | 'skipped'(끊었다). 방송이 끝나면 지운다
    return f'backend:{sid}:skip-state'


def needed_votes(viewers: int | None) -> int:
    """지금 듣는 사람의 절반 이상(올림). 1명 → 1, 2명 → 1, 3명 → 2, 10명 → 5. 모르면 1."""
    return max(1, math.ceil((viewers or 0) / 2))


async def skip_status(station, user_id: str | None, now: float | None = None) -> dict:
    """화면에 보낼 넘기기 상태. 넘길 곡이 없으면 song이 None이다."""
    now = time.time() if now is None else now
    redis, sid = station.redis, station.station_id
    song = await now_playing(redis, f'backend:{sid}', now)
    if not song:
        # 방금 넘긴 곡 — 다음 곡이 시작될 때까지 남는다. 화면은 이 값이 바뀌는 순간 "넘겼어요"를 띄운다
        playing, skipped = await redis.hmget(f'backend:{sid}:track-plan', ['playing', 'skipped'])
        return {'song': None, 'skipped': {'segmentId': skipped} if skipped and skipped == playing else None,
                'serverTime': now}
    segment_id = song['segment_id']
    async with redis.pipeline(transaction=False) as pipe:
        pipe.scard(votes_key(sid, segment_id))
        pipe.sismember(votes_key(sid, segment_id), user_id or '')
        pipe.hget(state_key(sid), segment_id)
        votes, mine, state = await pipe.execute()
    viewers = await station.presence.count(now)
    track = song.get('track') or {}
    started = song['started_at']
    opens_at = started + OPEN_AFTER_SEC
    closes_at = started + track.get('duration_ms', 0) / 1000 - CLOSE_BEFORE_SEC
    if not state:
        state = 'open' if opens_at <= now <= closes_at else 'closed'
    return {
        'song': {'segmentId': segment_id, 'title': track.get('title'), 'artist': track.get('artist'),
                 'source': song.get('source')},
        'votes': votes, 'needed': needed_votes(viewers), 'mine': bool(mine), 'state': state,
        'opensAt': opens_at, 'closesAt': closes_at, 'serverTime': now,
    }


def _talk_ready(publisher, ids, records, segment_id) -> bool:
    """끊은 뒤 바로 나갈 멘트가 대기열에 있는가 — 곡이 아니고, 아직 나가지 않은 것."""
    current = (publisher.current or {}).get('id')
    for key in ids:
        if key in (segment_id, current) or key not in records:
            continue
        if json.loads(records[key]).get('kind') == 'music':
            continue
        if publisher.journal.status(key) in DONE:
            continue
        return True
    return False


async def finish_skip(station, segment_id: str, wait: float) -> bool:
    """엔진의 곡 뒤 멘트를 기다렸다가 곡을 끊는다. 끊었으면 True — 그새 곡이 끝났으면 끊지 않는다.

    어느 쪽이든 넘긴 곡으로 적는다 — 화면이 "넘기는 중"에 머물지 않게.
    """
    redis, sid, publisher = station.redis, station.station_id, station.hls
    prefix = f'backend:{sid}'
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if (publisher.current or {}).get('id') != segment_id:
            break  # 송출기는 이미 다음으로 넘어갔다 — 끊을 곡이 없다
        async with redis.pipeline(transaction=True) as pipe:
            pipe.lrange(prefix + ':queue', 0, -1)
            pipe.hgetall(prefix + ':segments')
            ids, records = await pipe.execute()
        if _talk_ready(publisher, ids, records, segment_id):
            break
        await asyncio.sleep(POLL_SEC)
    cut = (publisher.current or {}).get('id') == segment_id
    if cut:
        async with publisher.cutting():
            pass
    async with redis.pipeline(transaction=True) as pipe:
        # now_playing이 이 곡을 끝난 것으로 본다 — playing은 다음 곡이 시작될 때까지 남는다
        pipe.hset(prefix + ':track-plan', 'skipped', segment_id)
        pipe.hset(state_key(sid), segment_id, 'skipped')
        await pipe.execute()
    return cut


async def start_skip(station, song: dict) -> bool:
    """기준을 넘은 곡을 넘기기 시작한다. 이미 시작했으면 아무것도 하지 않고 False."""
    redis, sid = station.redis, station.station_id
    segment_id = song['segmentId']
    if not await redis.hsetnx(state_key(sid), segment_id, 'skipping'):
        return False
    raw = await redis.hget(f'backend:{sid}:music-submissions', segment_id)
    track_ref = ((json.loads(raw) if raw else {}).get('track') or {}).get('track_ref') or segment_id
    # 엔진은 이걸 받고 곡 뒤 멘트를 바로 만든다. 모르는 엔진은 기록만 하고 무시한다 (manager EVENT_IGNORED)
    await redis.xadd(f'engine:{sid}:in', event_fields('track.skip', sid, {'track_ref': track_ref}))

    async def run():
        try:
            cut = await finish_skip(station, segment_id, station.settings.skip_wait_seconds)
            log.info('Skip %s on %s: %s', segment_id, sid, 'cut' if cut else 'song already over')
        except Exception:
            log.exception('Skip %s on %s failed', segment_id, sid)
        finally:
            station.notify()

    station.skip_task = asyncio.create_task(run())
    return True


class SkipInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # 누를 때 보던 곡 — 그새 곡이 바뀌었으면 다음 곡에 표가 들어가지 않게 409로 돌려보낸다
    segment_id: str = Field(min_length=1, max_length=128)


async def _started(station) -> dict:
    raw = await station.redis.get(f'backend:{station.station_id}:station')
    record = json.loads(raw) if raw else None
    if not record or record.get('status') != 'started':
        raise HTTPException(409, 'Station must be started')
    return record


def _skippable(station):
    if not station.settings.hls_enabled or station.hls is None:
        raise HTTPException(503, 'HLS is disabled')


@router.get('/stations/{station_id}/skip')
async def get_skip(station_id: str, request: Request, user: User):
    station = station_runtime(request, station_id)
    try:
        async with asyncio.timeout(3):
            return await skip_status(station, user['id'])
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None


@router.post('/stations/{station_id}/skip')
async def vote_skip(station_id: str, body: SkipInput, request: Request, user: User):
    """넘기기 한 표. 같은 곡에 다시 눌러도 표는 하나다. 기준을 넘거나 방장이 누르면 넘기기를 시작한다."""
    station = station_runtime(request, station_id)
    _skippable(station)
    try:
        async with asyncio.timeout(3):
            record = await _started(station)
            status = await skip_status(station, user['id'])
            song = status['song']
            if not song or song['segmentId'] != body.segment_id:
                raise HTTPException(409, 'Song changed')
            if status['state'] != 'open':
                raise HTTPException(409, f"Skip is {status['state']}")
            key = votes_key(station.station_id, body.segment_id)
            async with station.redis.pipeline(transaction=True) as pipe:
                pipe.sadd(key, user['id'])
                pipe.expire(key, VOTES_TTL_SEC)
                pipe.scard(key)
                _, _, votes = await pipe.execute()
            if record.get('owner_id') == user['id'] or votes >= status['needed']:
                await start_skip(station, song)
            station.notify()
            return await skip_status(station, user['id'])
    except (RedisError, TimeoutError):
        raise HTTPException(503, 'Redis unavailable') from None
