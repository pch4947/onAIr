"""Durable listener requests and atomic engine delivery on the local Redis instance."""
from datetime import datetime, timezone
import hashlib
import json
import time
from uuid import uuid4
from fastapi import HTTPException


# Check key types before writing: Redis scripts isolate commands but do not roll back errors.
# ARGV[9] = '1'이면 마지막 곡이 나가는 동안(draining)에도 받는다 (DRAINING_KINDS)
CREATE = """
local station = redis.call('GET', KEYS[5])
if station then
  local status = cjson.decode(station).status
  if status ~= 'started' and not (status == 'draining' and ARGV[9] == '1') then return {-1, ''} end
end
local expected = {'hash', 'hash', 'stream', 'list'}
for i = 1, 4 do
  local kind = redis.call('TYPE', KEYS[i]).ok
  if kind ~= 'none' and kind ~= expected[i] then
    return redis.error_reply('Unexpected request key type')
  end
end
local previous = redis.call('HGET', KEYS[2], ARGV[1])
if previous then
  local entry = cjson.decode(previous)
  if entry.fingerprint ~= ARGV[2] then return {0, ''} end
  return {1, entry.id}
end
redis.call('XADD', KEYS[3], '*', 'type', 'request.arrived', 'contract_version', '2',
  'event_id', ARGV[5], 'station_id', ARGV[6], 'at', ARGV[7], 'payload', ARGV[8])
redis.call('HSET', KEYS[1], ARGV[3], ARGV[4])
redis.call('HSET', KEYS[2], ARGV[1], cjson.encode({id=ARGV[3], fingerprint=ARGV[2]}))
redis.call('RPUSH', KEYS[4], cjson.encode({state='requested', at=tonumber(ARGV[7]), source='api', accepted=true}))
return {1, ARGV[3]}
"""


# Request states that end a request; everything else still counts as pending.
# v1: rejected·expired·played·failed, v2 (contract 10.4): reflected·not_on_air·cancelled as well.
TERMINAL_STATES = ('rejected', 'expired', 'played', 'failed', 'reflected', 'not_on_air', 'cancelled')
# request.arrived goes out as contract v2 (10.3, #157 step 3). The player chat box still sends the
# v1 kind story, which the engine already reads as chat, so it is renamed on the wire only.
WIRE_KINDS = {'story': 'chat'}
# 엔진이 엔딩 곡 소개까지 내고 방을 내려놓으면 상태는 draining이 되지만, 곡은 3~4분 더 나간다.
# 그동안 청취자끼리 나누는 채팅은 받는다 (#394). 엔진은 이미 떠나 읽지 않고(requested에 머문다),
# 엔진 입력 스트림에 쌓인 것은 정리(cleaning) 때 지워진다. 사연·신청곡은 읽을 코너도 틀 곡도 없어 받지 않는다
DRAINING_KINDS = ('story',)


class IdempotencyConflict(ValueError):
    pass


class RequestStore:
    def __init__(self, redis, station_id):
        self.redis = redis
        self.station_id = station_id
        self.prefix = f'backend:{station_id}'

    async def create(self, prompt, listener_id, kind, idempotency_key=None, listener_name=None,
                     track_title=None, track_artist=None, track_thumbnail_url=None):
        request_id = str(uuid4())
        entry = dict(id=request_id, prompt=prompt, listenerId=listener_id, listenerName=listener_name,
                     kind=kind, status='requested', trackTitle=track_title, trackArtist=track_artist,
                     trackThumbnailUrl=track_thumbnail_url,
                     createdAt=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
        fingerprint = hashlib.sha256(json.dumps([prompt, listener_id, kind], ensure_ascii=False).encode()).hexdigest()
        # Separate automatic keys from client-provided keys.
        key = 'client:' + hashlib.sha256(idempotency_key.encode()).hexdigest() if idempotency_key else 'auto:' + request_id
        arrived = dict(request_id=request_id, kind=WIRE_KINDS.get(kind, kind), body=prompt, requester_ref=listener_id)
        if listener_name:
            arrived['nickname'] = listener_name
        accepted, stored_id = await self.redis.eval(CREATE, 5, self.prefix + ':requests',
            self.prefix + ':request-keys', f'engine:{self.station_id}:in',
            self.prefix + ':request-history:' + request_id,
            self.prefix + ':station',
            key, fingerprint, request_id, json.dumps(entry, ensure_ascii=False),
            'evt_' + uuid4().hex, self.station_id, str(time.time()),
            json.dumps(arrived, ensure_ascii=False), '1' if kind in DRAINING_KINDS else '0')
        if accepted == -1:
            raise HTTPException(409, 'Station is not accepting requests')
        if not accepted:
            raise IdempotencyConflict()
        return await self.get(stored_id)

    @staticmethod
    def merge(raw, state):
        entry = json.loads(raw)
        if state:
            entry['status'] = json.loads(state)['state']
        return entry

    async def get(self, request_id):
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hget(self.prefix + ':requests', request_id)
            pipe.hget(self.prefix + ':request-states', request_id)
            raw, state = await pipe.execute()
        return self.merge(raw, state) if raw else None

    async def list(self):
        """이 채널의 현재 방송(끝났으면 마지막 방송) 요청. 같은 채널의 지난 방송 요청은 뺀다 (#250)."""
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hgetall(self.prefix + ':requests')
            pipe.hgetall(self.prefix + ':request-states')
            pipe.get(self.prefix + ':station')
            requests, states, station = await pipe.execute()
        # 요청은 방송이 started일 때만 받으므로 방송 생성 시각 이후 요청이 그 방송 것이다
        since = json.loads(station).get('created_at') if station else None
        entries = (self.merge(raw, states.get(key)) for key, raw in requests.items())
        if since is not None:
            entries = (entry for entry in entries if datetime.fromisoformat(entry['createdAt']).timestamp() >= since)
        return sorted(entries, key=lambda entry: (entry['createdAt'], entry['id']))

    async def metrics(self):
        pending = [entry for entry in await self.list() if entry['status'] not in TERMINAL_STATES]
        age = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(pending[0]['createdAt'])).total_seconds())) if pending else 0
        return dict(pendingRequestCount=len(pending), oldestRequestAgeSeconds=age,
                    requestStatsAvailable=True)
