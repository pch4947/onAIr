"""One station consumer; Redis-backed FIFO and dedup survive process restarts."""

import asyncio
import contextlib
import json
import logging
import socket
import uuid

from redis.exceptions import RedisError, ResponseError

from .contracts import (CornerChanged, Segment, StationStarted, StationRejected, TrackSuggest, VoteOpen, decode,
                        segment_record, validate_audio)
from ..board_stories import StoryFeed
from ..dj_picks import start_pick
from ..first_song import enqueue_first_song
from ..stations import StationStore
from ..streaming.tracks import MUSIC_SEGMENT_PREFIX

log = logging.getLogger(__name__)
GROUP = "backend"

# Dedicated keys owned by this module, on the single Redis instance used by this MVP.
ACCEPT = """
local kinds = {'hash','list','hash','hash','hash','hash'}
for i=1,6 do
 local t = redis.call('TYPE', KEYS[i]).ok
 if t ~= 'none' and t ~= kinds[i] then return redis.error_reply('Unexpected segment key type') end
end
local old = redis.call('HGET', KEYS[1], ARGV[1])
if old then
  if old == ARGV[2] then return 0 else return -1 end
end
if ARGV[3] == '1' and ARGV[4] ~= '' then
 local found = nil
 local playing = redis.call('HGET', KEYS[4], 'playing')
 -- 같은 곡이 여럿이면 다음 곡으로 알린 것을 예약한다 — 엔진은 그 곡(과 신청자)을 소개했다
 local announced = redis.call('HGET', KEYS[4], 'next')
 for _, id in ipairs(redis.call('LRANGE', KEYS[2], 0, -1)) do
  local meta = redis.call('HGET', KEYS[3], id)
  if id ~= playing and meta and cjson.decode(meta).track.track_ref == ARGV[4] then
   local state = redis.call('HGET', KEYS[6], id)
   local terminal = state and cjson.decode(state).state
   if terminal ~= 'PUBLISHED' and terminal ~= 'PLAYED' and terminal ~= 'FAILED' then
    if id == announced then found = id; break end
    found = found or id
   end
  end
 end
 if not found then return -2 end
 local frozen = redis.call('HGET', KEYS[4], 'frozen')
 if frozen then return -3 end
 redis.call('HSET', KEYS[4], 'frozen', found, 'next', found)
 redis.call('HSET', KEYS[5], ARGV[1], found)
end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
redis.call('RPUSH', KEYS[2], ARGV[1])
return 1
"""
QUARANTINE = """
if redis.call('HSETNX', KEYS[1], ARGV[1], '1') == 1 then
  redis.call('XADD', KEYS[2], '*', 'source_id', ARGV[1], 'reason', ARGV[2], 'data', ARGV[3])
end
"""
STATE = """
local old = redis.call('HGET', KEYS[1], ARGV[1])
if old then
  local p = string.find(old, '-')
  local q = string.find(ARGV[2], '-')
  local a, b = tonumber(string.sub(old,1,p-1)), tonumber(string.sub(ARGV[2],1,q-1))
  if a > b or (a == b and tonumber(string.sub(old,p+1)) >= tonumber(string.sub(ARGV[2],q+1))) then return 0 end
end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
local previous = redis.call('HGET', KEYS[2], ARGV[1])
local oldstate = previous and cjson.decode(previous).state or 'requested'
local newstate = cjson.decode(ARGV[3]).state
-- v1 상태 다음에 v2 상태가 와도 된다: 엔진이 방송 중에 보내는 계약 버전을 올릴 수 있다 (10.10절)
local v2 = {pooled=1,inboxed=1,collected=1,held=1,selected=1,
 reflected=1,not_on_air=1,expired=1,rejected=1,cancelled=1}
local allowed = {
 requested={screened=1,queued=1,generating=1,generated=1,rejected=1,expired=1},
 screened={queued=1,generating=1,generated=1,rejected=1,expired=1},
 queued={generating=1,generated=1,rejected=1,expired=1},
 generating={queued=1,generated=1,rejected=1},
 generated={rejected=1}
}
-- v2 종결 상태(reflected·not_on_air·expired·rejected·cancelled)에서는 더 바뀌지 않는다.
-- selected는 생성 실패나 인용 누락으로 pooled·inboxed로 되돌아갈 수 있다 (10.4절)
local open = {requested=1,screened=1,queued=1,generating=1,pooled=1,inboxed=1,collected=1,held=1,selected=1}
if open[oldstate] and v2[newstate] then allowed[oldstate] = allowed[oldstate] or {}; allowed[oldstate][newstate] = 1 end
if oldstate == newstate then return 0 end
if not allowed[oldstate] or not allowed[oldstate][newstate] then
 redis.call('RPUSH', KEYS[3], cjson.encode({state=newstate, previous=oldstate,
   at=ARGV[4], event_id=ARGV[5], source='engine', accepted=false, reason='invalid_transition'}))
 return 0
end
redis.call('HSET', KEYS[2], ARGV[1], ARGV[3])
redis.call('RPUSH', KEYS[3], cjson.encode({state=newstate, previous=oldstate,
   at=ARGV[4], event_id=ARGV[5], source='engine', accepted=true}))
return 1
"""


class EngineConsumer:
    def __init__(self, redis, settings):
        self.redis, self.settings = redis, settings
        self.prefix = f"backend:{settings.station_id}"
        self.stream = f"engine:{settings.station_id}:out"
        self.name = f"backend-{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self.lifecycle_lock = asyncio.Lock()
        self.state = None  # app.state — 첫 노래를 대기열에 넣을 때 MusicService가 필요하다

    async def ensure_group(self):
        try:
            await self.redis.xgroup_create(self.stream, GROUP, id="0-0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def quarantine(self, entry_id, fields, reason):
        await self.redis.eval(QUARANTINE, 2, self.prefix + ":dead-seen", self.stream + ":dead",
                              entry_id, reason, json.dumps(fields, ensure_ascii=False))
        await self.ack(entry_id)

    async def ack(self, entry_id):
        await self.redis.xack(self.stream, GROUP, entry_id)
        await self.redis.hdel(self.prefix + ":attempts", entry_id)

    async def handle(self, entry_id, fields):
        async with self.lifecycle_lock:
            await self._handle(entry_id, fields)
        # 요청 상태·투표·코너가 바뀌었을 수 있다 — 웹소켓 접속자에게 바로 알린다 (#312)
        if self.state is not None and hasattr(self.state, 'notify'):
            self.state.notify()

    async def _handle(self, entry_id, fields):
        try:
            event = decode(fields, self.settings.station_id)
        except (ValueError, TypeError):
            await self.quarantine(entry_id, fields, "invalid_contract")
            return
        raw = await self.redis.get(self.prefix + ':station')
        if raw:
            station = json.loads(raw)
            if (station['status'] in ('ended', 'cleaning')
                    or float(fields['at']) < station['created_at']):
                await self.ack(entry_id)
                return
        if isinstance(event, Segment):
            encoded = json.dumps(segment_record(event), sort_keys=True, ensure_ascii=False)
            old = await self.redis.hget(self.prefix + ":segments", event.id)
            if old is not None:
                if old != encoded:
                    await self.quarantine(entry_id, fields, "segment_id_conflict")
                else:
                    await self.ack(entry_id)
                return
            try:
                await asyncio.to_thread(validate_audio, self.settings.audio_dir, event)
            except OSError:
                attempts = await self.redis.hincrby(self.prefix + ":attempts", entry_id, 1)
                if attempts >= 3:
                    await self.quarantine(entry_id, fields, "audio_unavailable")
                return  # Keep pending for retry via XAUTOCLAIM.
            except ValueError:
                await self.quarantine(entry_id, fields, "invalid_audio_path_or_file")
                return
            intro_ref = event.music_ref if event.kind in ('speech', 'glue') else None
            result = await self.redis.eval(ACCEPT, 6, self.prefix + ":segments",
                self.prefix + ":queue", self.prefix + ':tracks', self.prefix + ':track-plan',
                self.prefix + ':intro-tracks', self.prefix + ':segment-states', event.id, encoded,
                '1' if self.settings.track_intro_enabled else '0', intro_ref or '')
            if result < 0:
                await self.quarantine(entry_id, fields,
                    'segment_id_conflict' if result == -1 else 'track_unavailable_or_reserved')
                return
        elif isinstance(event, (StationStarted, StationRejected)):
            store = StationStore(self.redis, self.settings.station_id)
            await store.result(fields['type'], event.model_dump(), float(fields['at']))
            if isinstance(event, StationStarted):
                # 엔진의 첫 멘트보다 먼저 대기열에 들어가야 오프닝이 "방금 들으신 곡"이 된다
                raw = await self.redis.get(store.key)
                if raw and self.state is not None:
                    await enqueue_first_song(self.state, json.loads(raw))
                await StoryFeed(self.redis, self.settings.station_id).offer_recent()
        elif isinstance(event, VoteOpen):
            # Like corner.changed: opened when its segment starts playing (journal.DELIVER).
            await self.redis.hset(self.prefix + ':vote-pending', event.segment_id,
                                  json.dumps(event.model_dump(), ensure_ascii=False))
        elif isinstance(event, TrackSuggest):
            # DJ 선곡 (3.4절, #295) — 검색과 음원 받기는 몇 분 걸릴 수 있어 뒤에서 한다
            if self.state is not None and getattr(self.state, 'music', None):
                start_pick(self.state, event)
        elif isinstance(event, CornerChanged):
            # The engine schedules ahead of the broadcast; this waits for the segment to start playing.
            await self.redis.hset(self.prefix + ':corner-pending', event.segment_id, json.dumps(
                event.model_dump(exclude={'segment_id'}, exclude_none=True), ensure_ascii=False))
        elif event.request_id.startswith(MUSIC_SEGMENT_PREFIX):
            # The engine tracks the comment and introduction; the song's own audio decides its state.
            await self.redis.rpush(self.prefix + ":request-history:" + event.request_id, json.dumps(dict(
                state=event.state, at=fields['at'], event_id=fields['event_id'], source='engine',
                accepted=False, reason='song_state_follows_playout')))
        else:
            # Source stream ID prevents older pending events overwriting newer states.
            await self.redis.eval(STATE, 3, self.prefix + ":request-versions",
                                  self.prefix + ":request-states", self.prefix + ":request-history:" + event.request_id,
                                  event.request_id, entry_id, json.dumps(event.model_dump(exclude_none=True)),
                                  fields['at'], fields['event_id'])
        await self.ack(entry_id)

    async def run(self):
        cursor = "0-0"
        while True:
            try:
                await self.ensure_group()
                reclaimed = await self.redis.xautoclaim(
                    self.stream, GROUP, self.name, min_idle_time=30000, start_id=cursor, count=20)
                cursor = reclaimed[0]
                for entry_id, fields in reclaimed[1]:
                    await self.handle(entry_id, fields)
                batches = await self.redis.xreadgroup(
                    GROUP, self.name, {self.stream: ">"}, count=20, block=1000)
                for _, entries in batches:
                    for entry_id, fields in entries:
                        await self.handle(entry_id, fields)
            except (RedisError, OSError):
                log.warning("Redis consumer unavailable; retrying in 3 seconds")
                await asyncio.sleep(3)
            except Exception:
                log.exception("Consumer processing failed; pending messages retained")
                await asyncio.sleep(3)


async def stop_consumer(task):
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
