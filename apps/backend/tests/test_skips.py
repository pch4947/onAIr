"""청취자 투표로 지금 나오는 곡을 넘긴다 (#405)."""
import asyncio
import contextlib
import json
import os
import time
import unittest
import uuid
from types import SimpleNamespace

import httpx
from redis.asyncio import Redis

from app.auth import get_current_user
from app.config import Settings
from app.main import create_app
from app.skips import needed_votes
from app.station_runtime import default_runtime
from app.streaming.tracks import now_playing
from test_test_controls import FakeJournal, segment

SONG = 'music_a'


class NeededVotesTests(unittest.TestCase):
    def test_half_rounded_up_at_least_one(self):
        for viewers, needed in [(None, 1), (0, 1), (1, 1), (2, 1), (3, 2), (4, 2), (10, 5), (11, 6)]:
            with self.subTest(viewers=viewers):
                self.assertEqual(needed_votes(viewers), needed)


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class SkipApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_skip_' + uuid.uuid4().hex
        self.prefix = f'backend:{self.station}'
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.station, hls_enabled=True,
                                       skip_wait_seconds=1.5))
        self.app.state.redis = self.redis
        self.runtime = default_runtime(self.app)
        self.cuts = 0
        self.hls = SimpleNamespace(current={'id': SONG, 'kind': 'music'}, journal=FakeJournal({}))

        @contextlib.asynccontextmanager
        async def cutting():
            self.cuts += 1
            yield True

        self.hls.cutting = cutting
        self.runtime.hls = self.hls
        self.runtime.presence = SimpleNamespace(count=self.viewer_count)
        self.viewers = 3
        self.user = {'id': 'u1', 'kind': 'member'}
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        await self.redis.set(self.prefix + ':station', json.dumps(
            {'station_id': self.station, 'owner_id': 'host', 'status': 'started', 'created_at': 1.0}))
        await self.play(started_ago=60, duration_sec=200)
        await self.redis.rpush(self.prefix + ':queue', SONG)
        await self.redis.hset(self.prefix + ':segments', SONG, segment(SONG, 'music'))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.path = f'/api/stations/{self.station}/skip'

    async def asyncTearDown(self):
        if self.runtime.skip_task:
            self.runtime.skip_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.runtime.skip_task
        await self.client.aclose()
        keys = [k async for k in self.redis.scan_iter(match=f'{self.prefix}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.station}:*')]
        if keys:
            await self.redis.delete(*keys)
        await self.redis.aclose()

    async def viewer_count(self, now):
        return self.viewers

    async def play(self, started_ago, duration_sec, song=SONG):
        await self.redis.hset(self.prefix + ':track-plan', mapping={'playing': song,
                                                                     'playing_at': str(time.time() - started_ago)})
        await self.redis.hset(self.prefix + ':music-submissions', song, json.dumps({
            'segment_id': song, 'source': 'request',
            'track': {'track_ref': 'yt:abc', 'title': '밤편지', 'artist': '아이유', 'duration_ms': duration_sec * 1000}},
            ensure_ascii=False))

    async def vote(self, user='u1', song=SONG):
        self.user = {'id': user, 'kind': 'member'}
        return await self.client.post(self.path, json={'segment_id': song})

    async def engine_events(self):
        return [(f['type'], json.loads(f['payload'])) for _, f in await self.redis.xrange(f'engine:{self.station}:in')]

    async def queue_talk(self, key='speech_after'):
        await self.redis.rpush(self.prefix + ':queue', key)
        await self.redis.hset(self.prefix + ':segments', key, segment(key))

    async def wait_skip(self):
        await asyncio.wait_for(self.runtime.skip_task, 5)

    async def test_status_before_any_vote(self):
        response = await self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['song'], {'segmentId': SONG, 'title': '밤편지', 'artist': '아이유', 'source': 'request'})
        await self.redis.hset(self.prefix + ':track-plan', 'playing_at', str(time.time() - 300))  # 곡이 그냥 끝났다
        self.assertEqual((await self.client.get(self.path)).json()['skipped'], None)
        self.assertEqual((body['votes'], body['needed'], body['mine'], body['state']), (0, 2, False, 'open'))

    async def test_one_vote_per_person_and_threshold_starts_the_skip(self):
        body = (await self.vote('u1')).json()
        self.assertEqual((body['votes'], body['needed'], body['mine'], body['state']), (1, 2, True, 'open'))
        body = (await self.vote('u1')).json()  # 같은 사람이 다시 눌러도 한 표
        self.assertEqual(body['votes'], 1)
        self.assertEqual(await self.engine_events(), [])
        await self.queue_talk()  # 엔진이 곡 뒤 멘트를 올려 둔 상태
        body = (await self.vote('u2')).json()
        self.assertEqual((body['votes'], body['state']), (2, 'skipping'))
        self.assertEqual(await self.engine_events(), [('track.skip', {'track_ref': 'yt:abc'})])
        await self.wait_skip()
        self.assertEqual(self.cuts, 1)
        self.assertIsNone(await now_playing(self.redis, self.prefix, time.time()))  # 넘긴 곡은 끝난 것으로 본다
        after = (await self.client.get(self.path)).json()
        self.assertEqual((after['song'], after['skipped']), (None, {'segmentId': SONG}))  # 화면의 "넘겼어요"
        self.assertEqual(await self.redis.hget(self.prefix + ':skip-state', SONG), 'skipped')

    async def test_votes_are_kept_when_listeners_leave(self):
        self.viewers = 10
        for user in ('u1', 'u2', 'u3'):
            await self.vote(user)
        self.viewers = 4  # 듣는 사람이 줄면 필요한 수도 줄고, 누른 표는 그대로다
        await self.queue_talk()
        body = (await self.vote('u4')).json()
        self.assertEqual((body['votes'], body['needed'], body['state']), (4, 2, 'skipping'))

    async def test_host_skips_alone(self):
        self.viewers = 20
        await self.queue_talk()
        body = (await self.vote('host')).json()
        self.assertEqual((body['votes'], body['needed'], body['state']), (1, 10, 'skipping'))
        await self.wait_skip()
        self.assertEqual(self.cuts, 1)

    async def test_waits_for_the_engine_then_cuts_anyway(self):
        # 엔진이 멘트를 보내지 않으면 skip_wait_seconds(1.5초) 뒤에 그냥 끊는다
        self.viewers = 1
        started = time.monotonic()
        await self.vote('u1')
        await self.wait_skip()
        self.assertGreaterEqual(time.monotonic() - started, 1.4)
        self.assertEqual(self.cuts, 1)

    async def test_cuts_as_soon_as_the_engine_talk_arrives(self):
        self.viewers = 1
        started = time.monotonic()
        await self.vote('u1')
        await asyncio.sleep(0.2)
        await self.queue_talk()
        await self.wait_skip()
        self.assertLess(time.monotonic() - started, 1.4)
        self.assertEqual(self.cuts, 1)

    async def test_no_cut_when_the_song_is_already_over(self):
        self.viewers = 1
        await self.vote('u1')
        self.hls.current = {'id': 'speech_next'}  # 기다리는 사이 송출기가 다음으로 넘어갔다
        await self.wait_skip()
        self.assertEqual(self.cuts, 0)
        # 끊지 않았어도 넘긴 곡으로 적는다 — 화면이 "넘기는 중"에 머물지 않는다
        self.assertEqual(await self.redis.hget(self.prefix + ':skip-state', SONG), 'skipped')
        self.assertEqual((await self.client.get(self.path)).json()['song'], None)

    async def test_vote_window_and_song_checks(self):
        await self.play(started_ago=2, duration_sec=200)  # 시작 5초 전 — 아직 못 누른다
        response = await self.vote('u1')
        self.assertEqual((response.status_code, response.json()['detail']), (409, 'Skip is closed'))
        await self.play(started_ago=180, duration_sec=200)  # 끝나기 20초 전 — 이미 못 누른다
        self.assertEqual((await self.vote('u1')).status_code, 409)
        await self.play(started_ago=60, duration_sec=200)
        response = await self.vote('u1', song='music_old')  # 누르는 사이 곡이 바뀌었다
        self.assertEqual((response.status_code, response.json()['detail']), (409, 'Song changed'))
        self.assertEqual(await self.redis.scard(self.prefix + f':skip-votes:{SONG}'), 0)

    async def test_skipping_song_takes_no_more_votes_and_skip_starts_once(self):
        self.viewers = 1
        await self.vote('u1')
        response = await self.vote('u2')
        self.assertEqual((response.status_code, response.json()['detail']), (409, 'Skip is skipping'))
        await self.wait_skip()
        self.assertEqual([kind for kind, _ in await self.engine_events()], ['track.skip'])

    async def test_station_must_be_started(self):
        await self.redis.set(self.prefix + ':station', json.dumps({'owner_id': 'host', 'status': 'draining'}))
        self.assertEqual((await self.vote('u1')).status_code, 409)
