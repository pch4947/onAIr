"""Single-station end detection and restart-safe cleanup; never infer death from a timeout."""
import asyncio
import json
import logging
import time
from uuid import uuid4

from fastapi import HTTPException

from .first_song import ensure_first_song_task
from .replays import replay_labels
from .streaming.hls import HlsPublisher
from .votes import VOTE_KEYS

log = logging.getLogger(__name__)
UPDATE = """
local raw = redis.call('GET', KEYS[1])
if raw ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""
CLEAN = """
local raw = redis.call('GET', KEYS[1])
if raw ~= ARGV[1] then return 0 end
local prefix = ARGV[4]
for _, key in ipairs({prefix .. ':requests', prefix .. ':request-states', prefix .. ':replay-sessions'}) do
 local kind = redis.call('TYPE', key).ok
 if kind ~= 'none' and kind ~= 'hash' then return redis.error_reply('Unexpected request key type') end
end
local requests = redis.call('HGETALL', prefix .. ':requests')
for i=1,#requests,2 do
 local kind = redis.call('TYPE', prefix .. ':request-history:' .. requests[i]).ok
 if kind ~= 'none' and kind ~= 'list' then return redis.error_reply('Unexpected request history type') end
 local previous = redis.call('HGET', prefix .. ':request-states', requests[i])
 if previous then cjson.decode(previous) end
end
local replays = redis.call('HGETALL', prefix .. ':replay-sessions')
for i=1,#replays,2 do cjson.decode(replays[i+1]) end
for i=2,#KEYS do
 if redis.call('EXISTS', KEYS[i]) == 1 then
  redis.call('RENAME', KEYS[i], ARGV[3] .. KEYS[i])
 end
end
-- 이미 끝난 요청은 그대로 둔다. v1 played·failed·rejected·expired, v2 reflected·not_on_air·cancelled (#291)
local terminal = {played=1, failed=1, rejected=1, expired=1, reflected=1, not_on_air=1, cancelled=1}
-- v2에서 아직 선택되지 못했거나 반영 전이던 입력은 방송 종료로 expired다 (계약 10.4절). v1 상태는 지금처럼 failed
local unselected = {pooled=1, inboxed=1, collected=1, held=1, selected=1}
for i=1,#requests,2 do
 local id = requests[i]
 local previous = redis.call('HGET', ARGV[4] .. ':request-states', id)
 local state = previous and cjson.decode(previous).state or 'requested'
 if not terminal[state] then
  local ended = unselected[state] and 'expired' or 'failed'
  redis.call('HSET', ARGV[4] .. ':request-states', id,
   cjson.encode({request_id=id, state=ended}))
  redis.call('RPUSH', ARGV[4] .. ':request-history:' .. id,
   cjson.encode({state=ended, previous=state, source='backend', reason='broadcast_ended',
    accepted=true, at=tonumber(ARGV[5])}))
 end
end
local station = cjson.decode(raw)
local labels = cjson.decode(ARGV[6])
redis.call('SET', ARGV[3] .. KEYS[1], raw)
for i=1,#replays,2 do
 local replay = cjson.decode(replays[i+1])
 if not replay.ownerId then
  replay.ownerId = station.owner_id
  if station.test then replay.test = true end
  -- 다시듣기 목록에 보일 방송 주제와 DJ 이름 (#442)
  for key, value in pairs(labels) do replay[key] = value end
  redis.call('HSET', prefix .. ':replay-sessions', replays[i], cjson.encode(replay))
 end
end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


ENGINE_STATUS_TTL_SECONDS = 2
# 방송 오디오(/hls) 요청이 이만큼 없으면 듣는 사람이 없다고 보고 방송을 끈다. 어드민 테스트 방송은 빼고,
# 방송을 만든 직후와 백엔드가 다시 뜬 직후에도 이만큼은 기다린다
UNHEARD_STOP_SEC = 5 * 60


async def engine_station_ids(http) -> set[str]:
    """엔진이 지금 띄우고 있는 방송 ID."""
    response = await http.get('/v1/engine/status', timeout=3)
    response.raise_for_status()
    stations = response.json().get('stations')
    if not isinstance(stations, list) or any(
            not isinstance(s, dict) or not isinstance(s.get('station_id'), str) for s in stations):
        raise ValueError('Invalid engine station list')
    return {s['station_id'] for s in stations}


class EngineStatusCache:
    """채널마다 5초에 한 번씩 엔진 상태를 묻지 않게, 잠깐 동안 한 번 받은 목록을 나눠 쓴다.

    실패는 기억하지 않는다. 다음 호출이 다시 묻는다.
    """

    def __init__(self, http, ttl=ENGINE_STATUS_TTL_SECONDS):
        self.http, self.ttl = http, ttl
        self.lock = asyncio.Lock()
        self.ids, self.fetched_at = None, 0.0

    async def station_ids(self) -> set[str]:
        async with self.lock:
            if self.ids is None or time.monotonic() - self.fetched_at > self.ttl:
                self.ids = await engine_station_ids(self.http)
                self.fetched_at = time.monotonic()
            return self.ids


class StationLifecycle:
    def __init__(self, station):
        """station: StationRuntime (hls, replay_sessions, settings, engine_http를 쓴다)."""
        self.state = station
        self.redis = station.redis
        self.sid = station.settings.station_id
        self.key = f'backend:{self.sid}:station'
        self.lock = asyncio.Lock()
        self.absences = 0
        self.observed = None
        self.watch_since = time.time()  # 재시작하면 마지막 요청 시각을 잃으므로 여기서부터 다시 센다

    def unheard(self, record, now):
        """진행 중인 방송인데 UNHEARD_STOP_SEC 동안 아무도 오디오를 받지 않았는가."""
        if record['status'] != 'started' or record.get('test') or not self.state.settings.hls_enabled:
            return False
        heard = max(record['created_at'], self.watch_since, getattr(self.state, 'last_listened', 0.0))
        return now - heard >= UNHEARD_STOP_SEC

    async def update(self, raw, record, status):
        record = dict(record, status=status, updated_at=time.time())
        encoded = json.dumps(record)
        if not await self.redis.eval(UPDATE, 1, self.key, raw, encoded):
            return None
        return encoded

    async def request_stop(self, owner, created_at):
        async with self.lock:
            raw = await self.redis.get(self.key)
            record = json.loads(raw) if raw else None
            if not record or record['owner_id'] != owner:
                raise HTTPException(404, 'Station not found')
            if record['created_at'] != created_at:
                raise HTTPException(409, 'Broadcast changed; reload before stopping')
            if record['status'] not in ('ended', 'cleaning', 'stopping'):
                updated = await self.update(raw, record, 'stopping')
                if updated is None:
                    raise HTTPException(409, 'Broadcast changed; retry')
                record = json.loads(updated)
            # The durable stopping state is retried by tick, even if this call disconnects.
            return record

    async def control_consumed(self, record):
        entry = record.get('control_id')
        if not entry:
            return record['status'] != 'preparing'  # Legacy records have no control ID.
        groups = await self.redis.xinfo_groups('engine:control')
        group = next((g for g in groups if g['name'] == 'engine'), None)
        number = lambda value: tuple(map(int, value.split('-')))
        if not group or number(group['last-delivered-id']) < number(entry):
            return False
        return not await self.redis.xpending_range('engine:control', 'engine', entry, entry, 1)

    async def output_drained(self):
        groups = await self.redis.xinfo_groups(f'engine:{self.sid}:out')
        group = next((g for g in groups if g['name'] == 'backend'), None)
        return bool(group and group.get('lag') == 0 and group['pending'] == 0)

    async def cleanup(self, raw, record):
        # cleaning is a durable recovery marker; creation remains blocked until the final SET.
        if record['status'] != 'cleaning':
            record = dict(record, cleanup_session=getattr(self.state.hls, 'session', None))
            raw = await self.update(raw, record, 'cleaning')
            if raw is None:
                return
            record = json.loads(raw)
        publisher = self.state.hls
        await publisher.stop()
        if getattr(publisher, 'vod_entries', None):
            publisher.write_vod_manifest(final=True)
        if record.get('cleanup_session') and self.state.replay_sessions:
            await self.state.replay_sessions.end(record['cleanup_session'], time.time())
        generation = record.get('generation') or str(record['created_at']).replace('.', '-')
        for suffix in ('', '-wal', '-shm'):
            source = publisher.directory / ('broadcast.sqlite' + suffix)
            if source.exists():
                destination = publisher.directory / f'ended-{generation}.sqlite{suffix}'
                if destination.exists():
                    raise RuntimeError('Archived journal already exists; refusing to overwrite')
                source.rename(destination)
        prefix = f'backend:{self.sid}'
        # Keep segment/request histories, personas, original audio and VOD. Archive live lists.
        keys = [prefix + ':' + name for name in (
            'queue', 'playlist', 'playlist-order', 'track-plan', 'tracks', 'intro-tracks',
            'music-submissions', 'corner-pending', 'current-corner', 'stories-sent', 'skip-state') + VOTE_KEYS]
        # The stopped engine's pending station.closed must never stop the next instance.
        # Engine absence and drained output are checked before rotating consumer groups.
        keys += [f'engine:{self.sid}:in', f'engine:{self.sid}:out']
        ended = dict(record, status='ended', updated_at=time.time(), ended_at=time.time())
        if await self.redis.eval(CLEAN, len(keys) + 1, self.key, *keys, raw,
                                 json.dumps(ended), f'archive:{generation}:', prefix, str(time.time()),
                                 json.dumps(replay_labels(record))):
            self.state.hls = HlsPublisher(self.redis, self.state.settings, self.state.replay_sessions)

    async def tick(self):
        async with self.lock:
            raw = await self.redis.get(self.key)
            if not raw:
                return
            record = json.loads(raw)
            status = record['status']
            if status == 'ended':
                return
            # 첫 노래를 받는 중에 백엔드가 재시작됐으면 다시 받는다 — 그동안 엔진은 방을 모른다
            ensure_first_song_task(self.state, record)
            if status == 'cleaning':
                await self.cleanup(raw, record)
                return
            if self.unheard(record, time.time()):
                updated = await self.update(raw, record, 'stopping')
                if updated is None:
                    return
                log.info('Stopping %s: nobody has listened for %d s', self.sid, UNHEARD_STOP_SEC)
                raw, record = updated, json.loads(updated)
                status = 'stopping'
            if status == 'stopping' and self.state.hls.started:
                await self.state.hls.stop()
            elif (status != 'stopping' and self.state.settings.hls_enabled
                  and not self.state.hls.started):
                await self.state.hls.start()
            cache = getattr(self.state, 'engine_status', None)
            present = self.sid in (await cache.station_ids() if cache else
                                   await engine_station_ids(self.state.engine_http))
            identity = record['created_at']
            if identity != self.observed:
                self.absences = 0
                self.observed = identity
            if status == 'stopping' and present:
                await self.redis.xadd(f'engine:{self.sid}:in', {
                    'type': 'station.closed', 'contract_version': '1', 'event_id': 'evt_' + uuid4().hex,
                    'station_id': self.sid, 'at': str(time.time()), 'payload': json.dumps({'reason': 'operator_stop'})})
            if present or not await self.control_consumed(record):
                self.absences = 0
                return
            self.absences += 1
            if self.absences < 3:
                return
            if status not in ('draining', 'stopping', 'rejected'):
                raw = await self.update(raw, record, 'draining')
                if raw is None:
                    return
                record = json.loads(raw)
            publisher = self.state.hls
            if publisher.journal:
                publisher.journal.repeat_playlist = False
            if record['status'] == 'draining' and self.state.settings.hls_enabled:
                snapshot = publisher.buffer_snapshot()
                if (snapshot['totalAudioEstimateSeconds'] is None or snapshot['totalAudioEstimateSeconds'] > 0
                        or publisher.active_id or publisher.recovery or publisher.finishing
                        or snapshot['pendingStateEvents']):
                    return
            if not await self.output_drained():
                return
            await self.cleanup(raw, record)

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                self.absences = 0
                log.exception('Station cleanup deferred; state retained for retry')
            await asyncio.sleep(5)
