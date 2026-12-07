"""청취 화면 자막 (#435): 엔진이 보낸 대본을 송출 시작 시각과 함께 남기고, 청취 화면에 내준다."""
import asyncio
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import AsyncMock

import httpx

from app.config import Settings
from app.main import create_app
from app.messaging.contracts import Segment, decode, segment_record
from app.station_runtime import default_runtime
from app.streaming.hls import CAPTION_GRACE_SECONDS, CAPTION_KEEP, HlsPublisher
from app.streaming.journal import Journal
from test_broadcast_runtime import segment
from test_consumer import payload
from test_contract_v2 import envelope, v2_segment

SCRIPT = '안녕하세요, 고요입니다. 오늘은 겨울 간식 이야기를 해 볼게요.'


def talk(key='talk', **extra):
    return {**segment(), 'id': key, 'text': SCRIPT} | extra


async def fetch(app, path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
        return await client.get(path)


class ContractTests(unittest.TestCase):
    def test_text_is_optional_in_both_versions(self):
        v1 = decode(envelope('segment.submitted', payload() | dict(text=SCRIPT), version='1'), 'st_test')
        v2 = decode(envelope('segment.submitted', v2_segment(text=SCRIPT)), 'st_test')
        self.assertEqual((v1.text, v2.text), (SCRIPT, SCRIPT))
        self.assertIsNone(decode(envelope('segment.submitted', payload(), version='1'), 'st_test').text)

    def test_empty_long_or_non_string_text_is_rejected(self):
        for text in ('', '가' * 5001, 123):
            with self.subTest(text=str(text)[:10]), self.assertRaises(ValueError):
                decode(envelope('segment.submitted', v2_segment(text=text)), 'st_test')

    def test_stored_record_without_text_is_the_same_as_before(self):
        # 배포 전에 저장된 기록과 글자까지 같아야, 다시 전달된 세그먼트가 id 충돌로 격리되지 않는다
        before = json.dumps({**payload(), 'input_refs': None, 'reflection_levels': None}, sort_keys=True)
        self.assertEqual(json.dumps(segment_record(Segment(**payload())), sort_keys=True), before)
        self.assertEqual(segment_record(Segment(**payload(), text=SCRIPT))['text'], SCRIPT)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.settings = Settings('127.0.0.1', 3000, hls_enabled=True, hls_dir=Path(self.directory.name))
        self.publisher = HlsPublisher(None, self.settings)
        self.publisher.directory.mkdir()

    def tearDown(self):
        self.directory.cleanup()

    def first_chunk(self, row, name):
        self.publisher.current = row
        self.publisher.publish(name, 2, True)
        self.publisher.add_caption(row, name)

    def test_caption_starts_at_the_program_date_time_of_its_first_fragment(self):
        self.first_chunk(talk(), 'talk_0.ts')
        [caption] = self.publisher.recent_captions()
        stamp = datetime.fromisoformat(self.publisher.fragment_times['talk_0.ts']).timestamp()
        self.assertEqual(caption, dict(segmentId='talk', text=SCRIPT, startedAt=stamp, durationMs=8000))
        # 청취자가 듣는 시각(발행 + 송출 지연) — 소리보다 먼저 화면에 갈 수 있지만 화면은 재생 위치로 늦춘다
        self.assertAlmostEqual(caption['startedAt'], time.time() + self.settings.broadcast_delay_seconds, delta=1)

    def test_songs_and_speech_without_a_script_have_no_caption(self):
        self.first_chunk({**segment('music'), 'id': 'song', 'text': SCRIPT}, 'song_0.ts')
        self.first_chunk({**segment(), 'id': 'plain'}, 'plain_0.ts')
        self.publisher.add_caption(talk('unpublished'), 'never_published.ts')
        self.assertEqual(self.publisher.recent_captions(), [])

    def test_only_recent_captions_are_kept(self):
        for index in range(CAPTION_KEEP + 2):
            self.first_chunk(talk(f'talk{index}'), f'talk{index}_0.ts')
        self.assertEqual([caption['segmentId'] for caption in self.publisher.recent_captions()],
                         [f'talk{index}' for index in range(2, CAPTION_KEEP + 2)])
        ended = time.time() + self.settings.broadcast_delay_seconds + 8 + CAPTION_GRACE_SECONDS + 1
        self.assertEqual(self.publisher.recent_captions(now=ended), [])

    def test_trim_only_shortens_and_callers_get_copies(self):
        self.first_chunk(talk(), 'talk_0.ts')
        self.publisher.trim_caption('talk', 2.5)
        self.publisher.trim_caption('talk', 60)
        self.publisher.trim_caption('unknown', 1)
        [caption] = self.publisher.recent_captions()
        self.assertEqual(caption['durationMs'], 2500)
        caption['text'] = 'changed'
        self.assertEqual(self.publisher.recent_captions()[0]['text'], SCRIPT)


class PlayoutTests(unittest.IsolatedAsyncioTestCase):
    """송출 루프에서: 첫 조각을 낼 때 한 번 남기고, 중간에 끊으면 나간 데까지로 줄인다."""

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.publisher = HlsPublisher(None, Settings('127.0.0.1', 3000, hls_dir=root))
        self.publisher.directory.mkdir()
        self.publisher.journal = Journal(root / 'journal.sqlite', 'st_test')
        self.rows = []
        self.seen = []
        self.publisher.prepare_next = self.prepare
        self.publisher.publish = self.publish
        self.publisher.fallback_chunks = AsyncMock(return_value=[('fallback', 0.05)])

    async def asyncTearDown(self):
        if self.publisher.task:
            self.publisher.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.publisher.task
        if self.publisher.preparation:
            self.publisher.preparation.cancel()
        self.publisher.journal.close()
        self.directory.cleanup()

    async def prepare(self):
        if self.publisher.holds or not self.rows:
            return None
        key, count = self.rows.pop(0)
        row = talk(key, duration_ms=count * 200)
        self.publisher.preparing = Segment.model_validate(row)
        self.publisher.journal.transition(row, 'MIXING')
        chunks = [(f'{key}_{index}.ts', 0.2) for index in range(count)]
        for name, _ in chunks:
            (self.publisher.directory / name).write_bytes(b'audio')
        self.publisher.unpublished_seconds += 0.2 * count
        self.publisher.active_id = key
        return row, chunks

    def publish(self, name, duration, boundary):
        self.publisher.fragment_times[name] = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        self.seen.append(self.publisher.current['id'] if self.publisher.current else 'fallback')

    async def play_until(self, key, count):
        self.publisher.task = asyncio.create_task(self.publisher.run())
        async with asyncio.timeout(3):
            while self.seen.count(key) < count:
                await asyncio.sleep(0.01)

    async def test_whole_segment_keeps_its_length(self):
        self.rows = [('short', 3)]
        await self.play_until('fallback', 1)
        self.assertEqual([(c['segmentId'], c['durationMs']) for c in self.publisher.captions], [('short', 600)])

    async def test_cut_segment_is_trimmed_to_what_went_out(self):
        self.rows = [('long', 20)]
        await self.play_until('long', 2)
        async with asyncio.timeout(1):
            async with self.publisher.cutting() as cut:
                self.assertTrue(cut)
        played = self.seen.count('long')
        self.assertLess(played, 20)
        [caption] = self.publisher.captions
        self.assertEqual(caption['durationMs'], round(sum(0.2 for _ in range(played)) * 1000))


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()

    async def asyncTearDown(self):
        self.directory.cleanup()

    async def test_recent_captions_without_login(self):
        app = create_app(Settings('127.0.0.1', 3000, station_id='st_cap', hls_enabled=True,
                                  hls_dir=Path(self.directory.name)))
        publisher = HlsPublisher(None, app.state.settings)
        publisher.directory.mkdir(parents=True)
        default_runtime(app).hls = publisher
        publisher.current = talk()
        publisher.publish('talk_0.ts', 2, True)
        publisher.add_caption(talk(), 'talk_0.ts')
        response = await fetch(app, '/api/stations/st_cap/captions')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual([(c['segmentId'], c['text']) for c in response.json()['captions']], [('talk', SCRIPT)])
        self.assertEqual((await fetch(app, '/api/stations/st_nope/captions')).status_code, 404)

    async def test_no_captions_without_hls(self):
        app = create_app(Settings('127.0.0.1', 3000, station_id='st_cap', hls_enabled=False))
        response = await fetch(app, '/api/stations/st_cap/captions')
        self.assertEqual(response.json(), {'captions': []})


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_queue_hides_scripts_not_yet_on_air(self):
        from redis.asyncio import Redis
        station = 'st_cap_' + uuid.uuid4().hex
        prefix = f'backend:{station}'
        redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        try:
            app = create_app(Settings('127.0.0.1', 3000, station_id=station))
            app.state.redis = redis
            # 앱 시작(lifespan)을 돌리지 않으므로 엔진 수신기 대신 키 접두사만 둔다
            default_runtime(app).engine_consumer = SimpleNamespace(prefix=prefix)
            await redis.rpush(prefix + ':queue', 'talk')
            await redis.hset(prefix + ':segments', 'talk', json.dumps(talk(station_id=station)))
            body = (await fetch(app, f'/api/stations/{station}/broadcast/queue')).json()
            self.assertEqual(body['segments'][0]['id'], 'talk')
            self.assertNotIn('text', body['segments'][0])
        finally:
            await redis.delete(prefix + ':queue', prefix + ':segments')
            await redis.aclose()
