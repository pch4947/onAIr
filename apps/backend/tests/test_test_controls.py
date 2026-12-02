"""테스트 화면 코너·페르소나·형식 전환: 어드민만, 재생 안 한 멘트만 버리고 엔진에 segment.discarded와 전환 이벤트 발행."""
from collections import deque
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
import unittest
import uuid

import httpx
from redis.asyncio import Redis

from app.auth import get_current_user
from app.board_stories import POSTS_KEY, READ_KEY, STORIES_SINCE_KEY, STORY_STATIONS_KEY
from app.config import Settings
from app.main import create_app
from app.test_controls import discardable_segments, public_decision
from app.station_runtime import default_runtime


def segment(key, kind='speech'):
    return json.dumps({'id': key, 'kind': kind, 'corner_type': 'topic_talk', 'duration_ms': 3000})


class FakeJournal:
    def __init__(self, claimed):
        self.claimed = claimed

    def status(self, key):
        return self.claimed.get(key)


def publisher(current=None, active_id=None, finishing=(), claimed=None):
    return SimpleNamespace(current={'id': current} if current else None, active_id=active_id,
                           finishing=deque((0, {'id': key}) for key in finishing), journal=FakeJournal(claimed or {}))


class DiscardableSegmentTests(unittest.TestCase):
    def test_only_untouched_speech_is_discarded(self):
        ids = ['playing', 'encoding', 'finishing', 'mixed', 'song', 'speech1', 'glue1', 'missing']
        records = {key: segment(key) for key in ids if key not in ('song', 'glue1', 'missing')}
        records |= {'song': segment('song', 'music'), 'glue1': segment('glue1', 'glue')}
        chosen = discardable_segments(publisher(current='playing', active_id='encoding', finishing=['finishing'],
                                                claimed={'mixed': 'MIXING'}), ids, records)
        self.assertEqual(chosen, ['speech1', 'glue1'])

    def test_nothing_to_discard_on_an_empty_queue(self):
        self.assertEqual(discardable_segments(publisher(), [], {}), [])


class PublicDecisionTests(unittest.TestCase):
    def test_quotes_carry_classification_without_requester(self):
        chat = {'request_id': 'r1', 'kind': 'chat', 'body': '컵라면이요', 'requester_ref': 'u1',
                'chat_type': 'standalone', 'rule': 'default', 'state': 'pooled', 'nickname': '밤샘러'}
        entry = {'id': 7, 'at': 10.0,
                 'context': {'corner': 'topic_talk', 'pending_requests': [chat]},
                 'decision': {'action': 'generate', 'corner_type': 'topic_talk', 'step': 'talk',
                              'quotes': ['r1', 'gone'], 'situation': 'normal', 'criterion': 'relevance'}}
        shown = public_decision(entry)
        self.assertEqual((shown['quotes'][0]['chat_type'], shown['quotes'][0]['rule']), ('standalone', 'default'))
        self.assertEqual(shown['quotes'][1], {'request_id': 'gone', 'kind': None, 'body': None,
                                              'chat_type': None, 'rule': None, 'state': None, 'nickname': None})
        self.assertNotIn('requester_ref', json.dumps(shown))
        self.assertEqual((shown['corner'], shown['step'], shown['criterion']), ('topic_talk', 'talk', 'relevance'))


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class CornerSkipApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_skip_' + uuid.uuid4().hex
        self.prefix = f'backend:{self.station}'
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.station, hls_enabled=True))
        self.app.state.redis = self.redis
        default_runtime(self.app).hls = publisher(current='playing')
        self.user = {'id': 'a1', 'kind': 'admin'}
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        await self.redis.set(self.prefix + ':station', json.dumps({'status': 'started'}))
        ids = ['playing', 'song', 'speech1', 'speech2']
        await self.redis.rpush(self.prefix + ':queue', *ids)
        await self.redis.hset(self.prefix + ':segments', mapping={
            key: segment(key, 'music' if key == 'song' else 'speech') for key in ids})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.path = f'/api/stations/{self.station}/corner-skip'

    async def asyncTearDown(self):
        await self.client.aclose()
        keys = [k async for k in self.redis.scan_iter(match=f'{self.prefix}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.station}:*')]
        if keys:
            await self.redis.delete(*keys)
        await self.redis.aclose()

    async def events(self):
        return [(f['type'], json.loads(f['payload'])) for _, f in await self.redis.xrange(f'engine:{self.station}:in')]

    async def test_skip_discards_unplayed_speech_and_tells_the_engine(self):
        response = await self.client.post(self.path, json={'corner': 'text_corner'})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {'corner': 'text_corner', 'discarded': 2})
        self.assertEqual(await self.redis.lrange(self.prefix + ':queue', 0, -1), ['playing', 'song'])
        self.assertEqual(await self.events(), [('segment.discarded', {'segment_ids': ['speech1', 'speech2']}),
                                               ('corner.skip', {'corner': 'text_corner'})])
        self.assertEqual(await self.redis.hlen(self.prefix + ':segments'), 4)  # 기록은 지우지 않는다

        again = await self.client.post(self.path, json={'corner': 'topic_talk'})
        self.assertEqual(again.json()['discarded'], 0)
        self.assertEqual((await self.events())[-1], ('corner.skip', {'corner': 'topic_talk'}))

    async def test_only_admins_on_a_started_station_with_a_valid_corner(self):
        self.user = {'id': 'u1', 'kind': 'member'}
        self.assertEqual((await self.client.post(self.path, json={'corner': 'text_corner'})).status_code, 403)
        self.user = {'id': 'a1', 'kind': 'admin'}
        for corner in ['', 'Text', 'text-corner', 'x' * 41]:
            with self.subTest(corner=corner):
                self.assertEqual((await self.client.post(self.path, json={'corner': corner})).status_code, 422)
        self.assertEqual((await self.client.post(
            '/api/stations/other/corner-skip', json={'corner': 'text_corner'})).status_code, 404)
        await self.redis.set(self.prefix + ':station', json.dumps({'status': 'preparing'}))
        self.assertEqual((await self.client.post(self.path, json={'corner': 'text_corner'})).status_code, 409)
        self.assertEqual(await self.events(), [])
        self.assertEqual(await self.redis.llen(self.prefix + ':queue'), 4)


def persona_body(dj_name='번개', voice='puck', **extra):
    return {'style': {'formality': 'casual', 'energy': 'high', 'humor': 'often'}, 'music_taste': [],
            'voice': voice, 'dj_name': dj_name, 'concept': '불금 하이텐션 수다 라디오', 'tone': '친구 같은 반말',
            'examples': ['와 다들 모였어?', '이거 실화야?', '가자 가자!'], 'signature_phrases': ['가자 가자!'],
            'forbidden': []} | extra


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class PersonaSwitchApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_persona_' + uuid.uuid4().hex
        self.prefix = f'backend:{self.station}'
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.station, hls_enabled=True))
        self.app.state.redis = self.redis
        default_runtime(self.app).hls = publisher(current='playing')
        self.user = {'id': 'a1', 'kind': 'admin'}
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.old = persona_body('고요', 'kore', persona_id='psn_old')
        self.record = {'station_id': self.station, 'owner_id': 'a1', 'status': 'started', 'created_at': 1.0,
                       'config': {'broadcast_minutes': 30, 'format': 'talk', 'persona': self.old},
                       'control_id': '1-0'}
        await self.redis.set(self.prefix + ':station', json.dumps(self.record, ensure_ascii=False))
        ids = ['playing', 'song', 'speech1']
        await self.redis.rpush(self.prefix + ':queue', *ids)
        await self.redis.hset(self.prefix + ':segments', mapping={
            key: segment(key, 'music' if key == 'song' else 'speech') for key in ids})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.path = f'/api/stations/{self.station}/persona'

    async def asyncTearDown(self):
        await self.client.aclose()
        keys = [k async for k in self.redis.scan_iter(match=f'{self.prefix}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.station}:*')]
        if keys:
            await self.redis.delete(*keys)
        await self.redis.aclose()

    async def events(self):
        return [(f['type'], json.loads(f['payload'])) for _, f in await self.redis.xrange(f'engine:{self.station}:in')]

    async def test_switch_updates_record_and_tells_the_engine(self):
        response = await self.client.post(self.path, json={'persona': persona_body()})
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertEqual((body['dj_name'], body['discarded']), ('번개', 1))
        self.assertTrue(body['persona_id'].startswith('psn_'))

        record = json.loads(await self.redis.get(self.prefix + ':station'))
        persona = record['config']['persona']
        self.assertEqual((persona['dj_name'], persona['voice'], persona['persona_id']), ('번개', 'puck', body['persona_id']))
        self.assertEqual(persona['music_taste'], [])  # 빈 배열이 객체로 바뀌지 않는다
        # 페르소나 말고는 그대로다
        self.assertEqual({k: v for k, v in record.items() if k not in ('config', 'updated_at')},
                         {k: v for k, v in self.record.items() if k != 'config'})
        self.assertEqual(record['config']['format'], 'talk')
        self.assertEqual(json.loads(await self.redis.hget(self.prefix + ':personas', body['persona_id']))['dj_name'],
                         '번개')

        self.assertEqual(await self.redis.lrange(self.prefix + ':queue', 0, -1), ['playing', 'song'])
        events = await self.events()
        self.assertEqual(events[0], ('segment.discarded', {'segment_ids': ['speech1']}))
        self.assertEqual(events[1][0], 'station.persona_changed')
        self.assertEqual(events[1][1]['persona'], persona)

    async def test_rejects_non_admins_unstarted_stations_and_bad_personas(self):
        self.user = {'id': 'u1', 'kind': 'member'}
        self.assertEqual((await self.client.post(self.path, json={'persona': persona_body()})).status_code, 403)
        self.user = {'id': 'a1', 'kind': 'admin'}
        for persona in [persona_body(persona_id='psn_x'), persona_body(dj_name=''),
                        persona_body(examples=['하나']), persona_body(unknown='x')]:
            with self.subTest(persona=persona):
                self.assertEqual((await self.client.post(self.path, json={'persona': persona})).status_code, 422)
        self.assertEqual((await self.client.post(
            '/api/stations/other/persona', json={'persona': persona_body()})).status_code, 404)
        await self.redis.set(self.prefix + ':station', json.dumps(dict(self.record, status='preparing')))
        self.assertEqual((await self.client.post(self.path, json={'persona': persona_body()})).status_code, 409)
        self.assertEqual(await self.events(), [])
        self.assertEqual(json.loads(await self.redis.get(self.prefix + ':station'))['config']['persona']['dj_name'],
                         '고요')
        self.assertEqual(await self.redis.llen(self.prefix + ':queue'), 3)


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class FormatSwitchApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_format_' + uuid.uuid4().hex
        self.prefix = f'backend:{self.station}'
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        await self.redis.delete(POSTS_KEY, READ_KEY, STORY_STATIONS_KEY)
        await self.redis.set(STORIES_SINCE_KEY, '0')
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.station, hls_enabled=True))
        self.app.state.redis = self.redis
        default_runtime(self.app).hls = publisher(current='playing')
        self.user = {'id': 'a1', 'kind': 'admin'}
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.record = {'station_id': self.station, 'owner_id': 'a1', 'status': 'started', 'created_at': 1.0,
                       'config': {'broadcast_minutes': 30, 'persona': persona_body('고요', 'kore', persona_id='psn_1'),
                                  'format': 'talk', 'corners': ['topic_talk', 'story_corner', 'text_corner'],
                                  'news_sections': None, 'intensity': 'mid'}}
        await self.set_record(self.record)
        await self.redis.rpush(self.prefix + ':queue', 'playing', 'speech1')
        await self.redis.hset(self.prefix + ':segments', mapping={key: segment(key) for key in ('playing', 'speech1')})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.path = f'/api/stations/{self.station}/format'

    async def asyncTearDown(self):
        await self.client.aclose()
        keys = [k async for k in self.redis.scan_iter(match=f'{self.prefix}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.station}:*')]
        await self.redis.delete(POSTS_KEY, READ_KEY, STORIES_SINCE_KEY, STORY_STATIONS_KEY, *keys)
        await self.redis.aclose()

    async def set_record(self, record):
        await self.redis.set(self.prefix + ':station', json.dumps(record, ensure_ascii=False))

    async def config(self):
        return json.loads(await self.redis.get(self.prefix + ':station'))['config']

    async def events(self):
        return [(f['type'], json.loads(f['payload'])) for _, f in await self.redis.xrange(f'engine:{self.station}:in')]

    async def test_switch_keeps_the_rest_and_tells_the_engine(self):
        response = await self.client.post(self.path, json={'format': 'music'})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {'format': 'music', 'discarded': 1})
        config = await self.config()
        self.assertEqual((config['format'], config['corners'], config['news_sections']), ('music', None, None))
        self.assertEqual({k: v for k, v in config.items() if k not in ('format', 'corners', 'news_sections')},
                         {k: v for k, v in self.record['config'].items() if k not in ('format', 'corners', 'news_sections')})
        self.assertEqual(await self.events(), [('segment.discarded', {'segment_ids': ['speech1']}),
                                               ('station.format_changed', {'format': 'music'})])
        self.assertEqual(await self.redis.lrange(self.prefix + ':queue', 0, -1), ['playing'])

    async def test_retired_format_and_corner_rejected_but_old_broadcasts_still_switch(self):
        # 뉴스 형식과 DJ 대 청취자 코너는 폐지했다 (#404) — 새로 고를 수 없다
        for body in [{'format': 'news'}, {'format': 'news', 'news_sections': ['it', 'economy']},
                     {'format': 'talk', 'corners': ['topic_talk', 'dj_vs_listeners']}]:
            with self.subTest(body=body):
                response = await self.client.post(self.path, json=body)
                self.assertEqual(response.status_code, 422)
                self.assertIn('retired', response.text)
        self.assertEqual(await self.events(), [])
        # 폐지 전에 만든 방(뉴스 방, 그 코너를 고른 방)은 그대로 읽히고 다른 형식으로 바꿀 수 있다
        for config in ({'format': 'news', 'corners': None, 'news_sections': ['it', 'economy']},
                       {'format': 'talk', 'corners': ['topic_talk', 'story_corner', 'dj_vs_listeners'],
                        'news_sections': None}):
            with self.subTest(config=config):
                await self.set_record(dict(self.record, config=dict(self.record['config'], **config)))
                response = await self.client.post(self.path, json={'format': 'music'})
                self.assertEqual(response.status_code, 202)
                self.assertEqual((await self.config())['format'], 'music')

    async def test_omitted_options_use_engine_defaults(self):
        response = await self.client.post(self.path, json={'format': 'music'})
        self.assertEqual(response.status_code, 202)
        config = await self.config()
        self.assertEqual((config['format'], config['corners'], config['news_sections']), ('music', None, None))
        self.assertEqual((await self.events())[-1], ('station.format_changed', {'format': 'music'}))

    async def test_back_to_talk_offers_stories_that_were_never_sent(self):
        await self.set_record(dict(self.record, config=dict(self.record['config'], format='music', corners=None)))
        written = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec='milliseconds')
        await self.redis.hset(POSTS_KEY, 'p1', json.dumps({
            'id': 'p1', 'authorId': 'u9', 'authorName': '글쓴이', 'title': '제목', 'body': '오늘 시험 끝났어요',
            'songRequestUrl': None, 'createdAt': written}, ensure_ascii=False))
        response = await self.client.post(self.path, json={
            'format': 'talk', 'corners': ['topic_talk', 'story_corner']})
        self.assertEqual(response.status_code, 202)
        kinds = [kind for kind, _ in await self.events()]
        self.assertEqual(kinds, ['segment.discarded', 'station.format_changed', 'board.story'])

        # 다시 보내지 않는다 — 같은 사연은 방송마다 한 번
        await self.client.post(self.path, json={'format': 'music'})
        await self.client.post(self.path, json={'format': 'talk', 'corners': ['topic_talk', 'story_corner']})
        self.assertEqual([kind for kind, _ in await self.events()].count('board.story'), 1)

    async def test_rejects_same_format_bad_options_non_admins_and_unstarted_stations(self):
        same = {'format': 'talk', 'corners': ['topic_talk', 'story_corner', 'text_corner']}
        self.assertEqual((await self.client.post(self.path, json=same)).status_code, 409)
        for body in [{'format': 'radio'}, {'format': 'news', 'corners': ['topic_talk', 'story_corner']},
                     {'format': 'talk', 'news_sections': ['it', 'economy']}, {'format': 'news', 'news_sections': ['it']},
                     {'format': 'news', 'news_sections': ['it', 'it']}, {'format': 'news', 'topic': 'x'}]:
            with self.subTest(body=body):
                self.assertEqual((await self.client.post(self.path, json=body)).status_code, 422)
        self.user = {'id': 'u1', 'kind': 'member'}
        self.assertEqual((await self.client.post(self.path, json={'format': 'music'})).status_code, 403)
        self.user = {'id': 'a1', 'kind': 'admin'}
        await self.set_record(dict(self.record, status='draining'))
        self.assertEqual((await self.client.post(self.path, json={'format': 'music'})).status_code, 409)
        self.assertEqual(await self.events(), [])
        self.assertEqual((await self.config())['format'], 'talk')
        self.assertEqual(await self.redis.llen(self.prefix + ':queue'), 2)



def decision(key, at, action='generate', quotes=()):
    chat = {'request_id': 'r1', 'kind': 'chat', 'body': '안녕', 'requester_ref': 'u1', 'chat_type': 'reaction',
            'rule': 'short_reaction', 'state': 'pooled', 'nickname': None}
    return {'id': key, 'at': at, 'context': {'corner': 'topic_talk', 'pending_requests': [chat]},
            'decision': {'action': action, 'corner_type': 'topic_talk', 'step': 'talk', 'quotes': list(quotes),
                         'situation': 'normal', 'criterion': 'recency'}}


def event(key, at, kind, summary):
    return {'id': key, 'at': at, 'kind': kind, 'summary': summary, 'data': {}}


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class DecisionApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_dec_' + uuid.uuid4().hex
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.station, hls_enabled=True))
        self.app.state.redis = self.redis
        self.user = {'id': 'a1', 'kind': 'admin'}
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        await self.redis.set(f'backend:{self.station}:station', json.dumps({'status': 'started', 'created_at': 100.0}))
        # 지난 방송(at < 100)과 이번 방송 결정이 섞인 엔진 로그. 한 페이지 2건씩
        self.log = [decision(1, 50.0), decision(2, 60.0, 'wait'), decision(3, 101.0, quotes=['r1']),
                    decision(4, 102.0, 'wait'), decision(5, 103.0, 'glue')]
        # 패널 이벤트 로그 — 지난 방송 1건, 이번 방송 2건
        self.events = [event(1, 55.0, 'corner', '코너 진입 · 오프닝'), event(2, 101.0, 'input', '입력 라우팅 · 채팅 → 채팅 후보'),
                       event(3, 102.5, 'generation', '생성 · 주제 토크 · LLM 1.2초 · 안전 검사 통과 · TTS 0.8초')]
        self.calls = []

        def engine(request):
            log = request.url.path.rsplit('/', 1)[-1]
            self.calls.append((log, dict(request.url.params)))
            if self.down:
                return httpx.Response(503)
            rows = self.log if log == 'decisions' else self.events
            after = int(request.url.params.get('after', 0))
            page = [d for d in rows if d['id'] > after][:2]
            more = any(d['id'] > (page[-1]['id'] if page else after) for d in rows)
            return httpx.Response(200, json={log: page, 'next': page[-1]['id'] if more else None})
        self.down = False
        self.app.state.engine_http = httpx.AsyncClient(transport=httpx.MockTransport(engine), base_url='http://engine')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.path = f'/api/stations/{self.station}/decisions'

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.app.state.engine_http.aclose()
        await self.redis.delete(f'backend:{self.station}:station')
        await self.redis.aclose()

    async def test_only_this_broadcast_without_waits_or_requester(self):
        import app.test_controls as controls
        page, controls.DECISION_PAGE = controls.DECISION_PAGE, 2
        try:
            body = (await self.client.get(self.path)).json()
            self.assertEqual([d['id'] for d in body['decisions']], [3, 5])
            self.assertEqual(body['next'], 5)
            self.assertEqual(body['decisions'][0]['quotes'][0]['rule'], 'short_reaction')
            self.assertNotIn('requester_ref', json.dumps(body))

            self.log.append(decision(6, 104.0))
            self.assertEqual([d['id'] for d in (await self.client.get(self.path, params={'after': 5})).json()['decisions']], [6])

            # 새로 들어와도 지난 방송 구간(1~2)은 다시 읽지 않는다
            self.calls.clear()
            await self.client.get(self.path)
            self.assertEqual(self.calls[0][1].get('after'), '2')
        finally:
            controls.DECISION_PAGE = page

    async def test_events_only_this_broadcast_with_their_own_cursor(self):
        import app.test_controls as controls
        page, controls.DECISION_PAGE = controls.DECISION_PAGE, 2
        events_path = f'/api/stations/{self.station}/events'
        try:
            await self.client.get(self.path)  # 결정 로그 읽기 위치(2)가 이벤트 로그에 섞이면 안 된다
            body = (await self.client.get(events_path)).json()
            self.assertEqual([e['id'] for e in body['events']], [2, 3])
            self.assertEqual(body['events'][1]['summary'], '생성 · 주제 토크 · LLM 1.2초 · 안전 검사 통과 · TTS 0.8초')
            self.assertEqual(set(body['events'][0]), {'id', 'at', 'kind', 'summary', 'data'})
            self.assertEqual(body['next'], 3)

            self.events.append(event(4, 104.0, 'aired', '송출 · 안녕하세요'))
            self.assertEqual([e['id'] for e in (await self.client.get(events_path, params={'after': 3})).json()['events']], [4])

            self.calls.clear()
            await self.client.get(events_path)
            self.assertEqual(self.calls[0], ('events', {'limit': '2', 'after': '1'}))

            self.user = {'id': 'u1', 'kind': 'member'}
            self.assertEqual((await self.client.get(events_path)).status_code, 403)
        finally:
            controls.DECISION_PAGE = page

    async def test_errors(self):
        self.user = {'id': 'u1', 'kind': 'member'}
        self.assertEqual((await self.client.get(self.path)).status_code, 403)
        self.user = {'id': 'a1', 'kind': 'admin'}
        self.assertEqual((await self.client.get('/api/stations/other/decisions')).status_code, 404)
        self.assertEqual((await self.client.get(self.path, params={'after': -1})).status_code, 422)
        self.down = True
        self.assertEqual((await self.client.get(self.path)).status_code, 503)
        await self.redis.delete(f'backend:{self.station}:station')
        self.down = False
        self.assertEqual((await self.client.get(self.path)).json(), {'decisions': [], 'next': None})


if __name__ == '__main__':
    unittest.main()
