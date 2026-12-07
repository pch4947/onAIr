"""Station API permissions, Redis atomic creation, and engine lifecycle round trip."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import uuid
import hashlib
from pydantic import ValidationError

import httpx
from redis.asyncio import Redis
from redis.exceptions import ResponseError, ConnectionError
from fastapi import HTTPException

from app.auth import get_current_user
from app.config import Settings
from app.main import create_app
from app.messaging.consumer import EngineConsumer
from app.stations import StationInput, StationStore, engine_call
from app.station_runtime import default_runtime


BODY = {'broadcast_minutes': 30, 'persona': {
    'style': {'formality': 'polite', 'energy': 'low', 'humor': 'rare'},
    'voice': 'dummy-feminine', 'dj_name': '새벽', 'concept': '스터디 방송',
    'tone': '차분한 존댓말', 'examples': ['안녕하세요.', '반가워요.', '쉬어 가요.']}}


class FormatInputTests(unittest.TestCase):
    def test_defaults_preserve_legacy_wire_and_fingerprint(self):
        body = StationInput(**BODY)
        self.assertEqual(body.format, 'talk')
        self.assertEqual(body.format_options(), {})
        self.assertEqual(body.legacy_fields(), BODY | {'topic': None, 'policy': 'naive_fifo'} | {
            'persona': body.persona.model_dump()})
        from pydantic import BaseModel
        from onair_schema import Persona
        class OldInput(BaseModel):
            broadcast_minutes: int
            persona: Persona
            topic: str | None = None
            policy: str = 'naive_fifo'
        self.assertEqual(json.dumps(body.legacy_fields(), ensure_ascii=False, separators=(',', ':')),
                         OldInput(**BODY).model_dump_json())

    def test_formats_match_engine_m3_options(self):
        for fields in [{'format': 'music', 'intensity': 'low'},
                       {'format': 'talk', 'corners': ['story_corner', 'topic_talk'], 'intensity': 'high'}]:
            body = StationInput(**(BODY | fields))
            self.assertEqual(body.format_options()['format'], fields['format'])
            self.assertNotIn('experiment', body.format_options())

    def test_retired_format_and_corner_rejected(self):
        # 뉴스 형식과 DJ 대 청취자 코너는 폐지했다 (#404) — 새 방에서는 고를 수 없다
        for fields in [{'format': 'news', 'news_sections': ['general', 'it']}, {'format': 'news'},
                       {'format': 'talk', 'corners': ['topic_talk', 'dj_vs_listeners']}]:
            with self.subTest(fields=fields), self.assertRaisesRegex(ValidationError, 'retired'):
                StationInput(**(BODY | fields))

    def test_mismatched_duplicate_unknown_or_experiment_fields_rejected(self):
        for fields in [{'format': 'music', 'corners': ['story_corner', 'topic_talk']},
                       {'news_sections': ['general', 'it']},
                       {'corners': ['story_corner', 'story_corner']},
                       {'corners': ['topic_talk']}, {'corners': ['unknown', 'topic_talk']},
                       {'format': 'news', 'news_sections': ['it', 'it']}, {'experiment': None}]:
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                StationInput(**(BODY | fields))


class StationApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_lookup_and_redis_failure(self):
        app = create_app(Settings('127.0.0.1', 3000))
        app.dependency_overrides[get_current_user] = lambda: {'id': 'u1'}
        default_runtime(app).hls = SimpleNamespace(ready=True)
        default_runtime(app).stations = SimpleNamespace(key='station')
        app.state.redis = SimpleNamespace(get=AsyncMock(return_value=json.dumps({
            'station_id': 'st_local_dev', 'owner_id': 'u2', 'status': 'started'})))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.get('/api/stations/st_local_dev')).status_code, 404)
            app.state.redis.get.return_value = json.dumps({
                'station_id': 'st_local_dev', 'owner_id': 'u1', 'status': 'started'})
            self.assertEqual((await client.get('/api/stations/st_local_dev')).status_code, 200)
            app.state.redis.get.side_effect = ConnectionError('offline')
            self.assertEqual((await client.get('/api/stations/st_local_dev')).status_code, 503)

    async def test_request_input_is_validated_for_a_logged_in_listener(self):
        app = create_app(Settings('127.0.0.1', 3000))
        app.dependency_overrides[get_current_user] = lambda: {'id': 'user-1', 'name': '로그인이름'}
        default_runtime(app).requests = SimpleNamespace(create=AsyncMock(return_value={'id': 'req-1', 'listenerId': 'user-1'}))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            for body in [{}, {'prompt': ''}, {'prompt': 5}, {'prompt': '노래 부탁해요', 'kind': 'mood'},
                         {'prompt': 'x' * 1001, 'kind': 'message'}]:
                with self.subTest(body=body):
                    self.assertEqual((await client.post('/api/stations/st_local_dev/requests', json=body)).status_code, 422)
            default_runtime(app).requests.create.assert_not_awaited()
            sent = {'prompt': '안녕', 'kind': 'message', 'listenerId': 'someone-else'}
            result = await client.post('/api/stations/st_local_dev/requests', json=sent)
            self.assertEqual(result.status_code, 202)
            self.assertEqual(result.json()['request'], {'id': 'req-1', 'mine': True})
            args, kwargs = default_runtime(app).requests.create.await_args
            self.assertEqual(args[:3], ('안녕', 'user-1', 'message'))
            self.assertIsNone(kwargs['listener_name'])
            # 사연은 1000자까지 받는다 (#401)
            long_message = {'prompt': '가' * 1000, 'kind': 'message'}
            self.assertEqual((await client.post('/api/stations/st_local_dev/requests', json=long_message)).status_code, 202)
            await client.post('/api/stations/st_local_dev/requests', json=sent | {'listenerName': '다른사람'})
            self.assertEqual(default_runtime(app).requests.create.await_args.kwargs['listener_name'], '로그인이름')
    async def test_stream_state_reports_current_corner_only_while_on_air(self):
        app = create_app(Settings('127.0.0.1', 3000))
        default_runtime(app).hls = SimpleNamespace()
        default_runtime(app).presence = SimpleNamespace(count=AsyncMock(return_value=0))
        default_runtime(app).requests = SimpleNamespace(metrics=AsyncMock(return_value={}))
        corner = dict(corner='topic_talk', title='오늘의 이야기', contract=dict(chat='quote'))
        status = {'status': 'started', 'config': {}}
        async def get(key):
            return json.dumps(corner if key.endswith(':current-corner') else status)
        app.state.redis = SimpleNamespace(get=get, hget=AsyncMock(return_value=None))  # 투표 없음
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.get('/api/stations/st_local_dev/stream/state')).json()['currentCorner'], corner)
            status = {'status': 'stopping', 'config': {}}
            self.assertIsNone((await client.get('/api/stations/st_local_dev/stream/state')).json()['currentCorner'])

    async def test_stream_state_reports_station_format(self):
        app = create_app(Settings('127.0.0.1', 3000))
        default_runtime(app).hls = SimpleNamespace()
        default_runtime(app).presence = SimpleNamespace(count=AsyncMock(return_value=0))
        default_runtime(app).requests = SimpleNamespace(metrics=AsyncMock(return_value={}))
        app.state.redis = SimpleNamespace(get=AsyncMock(), hget=AsyncMock(return_value=None))  # 투표 없음
        cases = [(json.dumps({'status': 'started', 'config': {}}), 'started', 'talk'),
                 (json.dumps({'status': 'started', 'config': {'format': 'music'}}), 'started', 'music'),
                 (None, 'idle', None)]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            for raw, status, station_format in cases:
                with self.subTest(station_format=station_format):
                    app.state.redis.get.return_value = raw
                    result = (await client.get('/api/stations/st_local_dev/stream/state')).json()
                    self.assertEqual(result['stationStatus'], status)
                    self.assertEqual(result['stationFormat'], station_format)

    async def test_stream_state_reports_current_dj_name(self):
        app = create_app(Settings('127.0.0.1', 3000))
        default_runtime(app).hls = SimpleNamespace()
        default_runtime(app).presence = SimpleNamespace(count=AsyncMock(return_value=0))
        default_runtime(app).requests = SimpleNamespace(metrics=AsyncMock(return_value={}))
        app.state.redis = SimpleNamespace(get=AsyncMock(), hget=AsyncMock(return_value=None))  # 투표 없음
        cases = [(json.dumps({'status': 'started', 'config': {'persona': {'dj_name': '번개'}}}), '번개'),
                 (json.dumps({'status': 'started', 'config': {}}), None),
                 (json.dumps({'status': 'started', 'config': None}), None),
                 (None, None)]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            for raw, dj_name in cases:
                with self.subTest(raw=raw):
                    app.state.redis.get.return_value = raw
                    self.assertEqual((await client.get('/api/stations/st_local_dev/stream/state')).json()['djName'], dj_name)

    async def test_dj_info_shows_only_public_persona_fields(self):
        """청취 화면의 DJ 정보 (#353): 보여 줄 필드만 싣고, 금지 사항·대본 예시·persona_id는 싣지 않는다."""
        app = create_app(Settings('127.0.0.1', 3000))
        persona = BODY['persona'] | {'persona_id': 'psn_secret', 'music_taste': ['발라드', '인디'],
                                     'signature_phrases': ['천천히 가요'], 'forbidden': ['정치 이야기']}
        record = {'status': 'started', 'config': {'persona': persona, 'format': 'talk', 'topic': '겨울 간식'}}
        app.state.redis = SimpleNamespace(get=AsyncMock(return_value=json.dumps(record)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            # 로그인(게스트 포함)이 필요하다
            self.assertEqual((await client.get('/api/stations/st_local_dev/dj')).status_code, 401)
            for user in [{'id': 'u1', 'role': 'user'}, {'id': 'g1', 'role': 'guest'}]:
                app.dependency_overrides[get_current_user] = lambda user=user: user
                with self.subTest(role=user['role']):
                    response = await client.get('/api/stations/st_local_dev/dj')
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {'dj': {
                        'name': '새벽', 'concept': '스터디 방송', 'tone': '차분한 존댓말',
                        'style': {'formality': 'polite', 'energy': 'low', 'humor': 'rare'},
                        'musicTaste': ['발라드', '인디'], 'signaturePhrases': ['천천히 가요'],
                        'voice': 'dummy-feminine'}, 'format': 'talk', 'topic': '겨울 간식'})
                    for private in ('psn_secret', '정치 이야기', '반가워요.'):
                        self.assertNotIn(private, response.text)
            # 형식을 고르지 않은 방송은 talk, 선택 필드가 없으면 빈 목록
            minimal = {'status': 'started', 'config': {'persona': {'dj_name': '번개'}}}
            app.state.redis.get.return_value = json.dumps(minimal)
            body = (await client.get('/api/stations/st_local_dev/dj')).json()
            self.assertEqual((body['format'], body['topic'], body['dj']['musicTaste'], body['dj']['signaturePhrases']),
                             ('talk', None, [], []))
            # 방송 기록이 없거나 DJ가 없으면 404
            for raw in [None, json.dumps({'status': 'started', 'config': {}})]:
                app.state.redis.get.return_value = raw
                self.assertEqual((await client.get('/api/stations/st_local_dev/dj')).status_code, 404)
            app.state.redis.get.side_effect = TimeoutError
            self.assertEqual((await client.get('/api/stations/st_local_dev/dj')).status_code, 503)

    async def test_proxy_timeout_unavailable_and_validation(self):
        upstream = SimpleNamespace(request=AsyncMock())
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine_http=upstream)))
        for exc, status in [(httpx.ReadTimeout('private'), 504), (httpx.ConnectError('private'), 503)]:
            upstream.request.side_effect = exc
            with self.assertRaises(HTTPException) as caught:
                await engine_call(request, 'GET', '/v1/voices')
            self.assertEqual(caught.exception.status_code, status)
            self.assertNotIn('private', str(caught.exception.detail))
        upstream.request.side_effect = None
        for payload in ({'errors': [{'field': 'persona.voice', 'reason': 'unknown'}]},
                        {'detail': [{'loc': ['body', 'form', 'voice'], 'msg': 'Required'}]}):
            upstream.request.return_value = httpx.Response(422, json=payload)
            result = await engine_call(request, 'POST', '/v1/personas/check')
            self.assertEqual(result.status_code, 422)
            self.assertEqual(json.loads(result.body), payload)
        upstream.request.return_value = httpx.Response(503, text='private credentials')
        with self.assertRaises(HTTPException) as caught:
            await engine_call(request, 'GET', '/v1/voices')
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn('private', caught.exception.detail)

    async def test_auth_validation_proxy_errors_and_readiness(self):
        app = create_app(Settings('127.0.0.1', 3000))
        default_runtime(app).hls = SimpleNamespace(ready=True)
        default_runtime(app).stations = SimpleNamespace(create=AsyncMock(return_value={
            'station_id': 'st_local_dev', 'status': 'preparing', 'owner_id': 'u1', 'generation': 'g1',
            'retry_key': 'private', 'fingerprint': 'private'}))
        self.enterContext(patch('app.personas.PersonaShelf.remember', AsyncMock()))  # 내 DJ 기억은 test_personas
        app.state.redis = SimpleNamespace(mget=AsyncMock(return_value=[None]))  # every channel free
        app.state.engine_http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={'voices': [{'id': 'dummy'}]})),
            base_url='http://engine')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.get('/api/voices')).status_code, 401)
            self.assertEqual((await client.post('/api/stations', json=BODY, headers={'Idempotency-Key': 'one'})).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: {'id': 'u1', 'kind': 'guest'}
            # 게스트 방송을 다시 막으면(GUESTS_CAN_BROADCAST = False) 방송 생성과 페르소나 초안·검사가 403이다
            with patch('app.auth.GUESTS_CAN_BROADCAST', False):
                for path, body, headers in (('/api/stations', BODY, {'Idempotency-Key': 'one'}),
                                            ('/api/personas/drafts', {'form': {}}, {}),
                                            ('/api/personas/check', {'persona': {}}, {})):
                    with self.subTest(path=path):
                        self.assertEqual((await client.post(path, json=body, headers=headers)).status_code, 403)
                self.assertEqual((await client.get('/api/voices')).status_code, 200)
            default_runtime(app).stations.create.assert_not_awaited()
            # kind가 없는 계정은 게스트 도입 전에 가입한 일반 회원이다. 데모 기간에는 게스트도 만든다
            for kind in ('admin', None, 'guest'):
                app.dependency_overrides[get_current_user] = lambda kind=kind: {'id': 'u1', 'kind': kind}
                with self.subTest(kind=kind):
                    self.assertEqual((await client.post('/api/stations', json=BODY, headers={'Idempotency-Key': 'one'})).status_code, 202)
            app.dependency_overrides[get_current_user] = lambda: {'id': 'u1', 'kind': 'member'}
            self.assertEqual((await client.post('/api/stations', json=BODY)).status_code, 422)
            headers = {'Idempotency-Key': 'one'}
            self.assertEqual((await client.post('/api/stations', json={**BODY, 'first_song': {}}, headers=headers)).status_code, 422)
            result = await client.post('/api/stations', json=BODY, headers=headers)
            self.assertEqual(result.status_code, 202)
            self.assertNotIn('private', result.text)
            self.assertEqual(result.json()['station']['status'], 'preparing')
            self.assertFalse(result.json()['station']['hls_ready'])  # HLS disabled
            self.assertEqual((await client.get('/api/voices')).json()['voices'][0]['id'], 'dummy')
            await app.state.engine_http.aclose()
            app.state.engine_http = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda req: httpx.Response(401, text='secret-token')), base_url='http://engine')
            result = await client.get('/api/voices')
            self.assertEqual(result.status_code, 502)
            self.assertNotIn('secret-token', result.text)
        await app.state.engine_http.aclose()


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class StationRedisTests(unittest.IsolatedAsyncioTestCase):
    async def test_format_selection_is_saved_and_forwarded_once(self):
        body = StationInput(**(BODY | {'format': 'talk', 'corners': ['topic_talk', 'story_corner']}))
        first = await self.store.create(body, 'u1', 'format-retry')
        second = await self.store.create(body, 'u1', 'format-retry')
        self.assertEqual(first, second)
        entries = [fields for _, fields in await self.redis.xrange('engine:control')
                   if fields.get('station_id') == self.station]
        self.assertEqual(len(entries), 1)
        payload = json.loads(entries[0]['payload'])
        self.assertEqual(payload['format'], 'talk')
        self.assertEqual(payload['corners'], ['topic_talk', 'story_corner'])
        self.assertEqual(payload['intensity'], 'mid')
        self.assertNotIn('experiment', payload)
        self.assertEqual(first['config'], payload)

    async def asyncSetUp(self):
        self.station = 'st_creation_' + uuid.uuid4().hex
        # Separate logical DB: never clean or consume the user's engine:control stream.
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.store = StationStore(self.redis, self.station)

    async def asyncTearDown(self):
        keys = [k async for k in self.redis.scan_iter(match=f'backend:{self.station}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.station}:*')]
        if keys:
            await self.redis.delete(*keys)
        # Delete only control entries for this test station, never the shared stream.
        for entry_id, fields in await self.redis.xrange('engine:control'):
            if fields.get('station_id') == self.station:
                await self.redis.xdel('engine:control', entry_id)
        await self.redis.aclose()

    async def test_concurrent_creation_and_actual_engine_started(self):
        body = StationInput.model_validate(BODY)
        records = await asyncio.gather(*(self.store.create(body, 'u1', 'retry') for _ in range(4)))
        self.assertTrue(all(row == records[0] for row in records))
        entries = [(eid, fields) for eid, fields in await self.redis.xrange('engine:control')
                   if fields.get('station_id') == self.station]
        self.assertEqual(len(entries), 1)
        with self.assertRaises(HTTPException) as conflict:
            await self.store.create(body, 'u2', 'retry')
        self.assertEqual(conflict.exception.status_code, 409)
        from onair_engine.engine import EngineSettings
        from onair_engine.manager import EngineManager
        from onair_engine.transport import RedisTransport
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = EngineSettings(audio_dir=root / 'audio', sqlite_path=root / 'metrics.sqlite',
                formats_dir=Path(__file__).resolve().parents[2] / 'engine/config/formats',
                safety_rules_path=Path(__file__).resolve().parents[2] / 'engine/config/safety_rules.yaml',
                chat_rules_path=Path(__file__).resolve().parents[2] / 'engine/config/chat_rules.yaml')
            manager = EngineManager(settings, transport_factory=lambda sid:
                RedisTransport('redis://127.0.0.1:6379/15', sid))
            consumer = EngineConsumer(self.redis, Settings('127.0.0.1', 3000, station_id=self.station))
            try:
                fields = entries[0][1]
                await manager.handle_event({'type': fields['type'], 'station_id': self.station,
                                            'payload': json.loads(fields['payload']), 'at': float(fields['at'])})
                async with asyncio.timeout(15):
                    while True:
                        messages = await self.redis.xrange(f'engine:{self.station}:out')
                        started = [(eid, f) for eid, f in messages if f['type'] == 'station.started']
                        if started:
                            break
                        await asyncio.sleep(0.1)
                await consumer.ensure_group()
                await consumer.handle(*started[0])
                await consumer.handle(*started[0])
                record = json.loads(await self.redis.get(self.store.key))
                self.assertEqual(record['status'], 'started')
                self.assertEqual(record['created_at'], records[0]['created_at'])
                self.assertEqual(record['config']['persona']['music_taste'], [])
                self.assertEqual(record['engine_result']['topic'], BODY['persona']['concept'])
            finally:
                await manager.close_all()

    async def test_rejection_stale_event_and_wrong_key_no_partial_write(self):
        await self.redis.set(f'backend:{self.station}:personas', 'wrong-type')
        with self.assertRaises(ResponseError):
            await self.store.create(StationInput.model_validate(BODY), 'u1', 'retry')
        self.assertIsNone(await self.redis.get(self.store.key))
        await self.redis.delete(f'backend:{self.station}:personas')
        row = await self.store.create(StationInput.model_validate(BODY), 'u1', 'retry')
        await self.store.result('station.started', {'topic': 'old'}, row['created_at'] - 1)
        self.assertEqual(json.loads(await self.redis.get(self.store.key))['status'], 'preparing')
        consumer = EngineConsumer(self.redis, Settings('127.0.0.1', 3000, station_id=self.station))
        await consumer.ensure_group()
        fields = dict(type='station.rejected', contract_version='1', event_id='evt_test',
            station_id=self.station, at=str(row['created_at'] + 1),
            payload=json.dumps({'reason': 'unknown_voice', 'detail': 'Unknown voice'}))
        eid = await self.redis.xadd(consumer.stream, fields)
        await consumer.handle(eid, fields)
        self.assertEqual(json.loads(await self.redis.get(self.store.key))['status'], 'rejected')
