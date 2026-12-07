"""내 DJ (#437): 방송에 쓴 DJ를 기억하고, 마이페이지에서 보고 고치고 지운다."""
import asyncio
import json
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import uuid

import httpx
from onair_schema import Persona
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app import personas
from app.auth import get_current_user
from app.config import Settings
from app.main import create_app
from app.personas import PersonaShelf, personas_key
from app.station_runtime import default_runtime
from app.stations import StationInput, StationStore, station_fingerprint

PERSONA = {'style': {'formality': 'polite', 'energy': 'low', 'humor': 'rare'},
           'voice': 'dummy-feminine', 'dj_name': '새벽', 'concept': '스터디 방송',
           'tone': '차분한 존댓말', 'examples': ['안녕하세요.', '반가워요.', '쉬어 가요.']}
BODY = {'broadcast_minutes': 30, 'persona': PERSONA}
PRESET = 'dj_' + '0' * 32


def edited(**fields):
    return {**PERSONA, **fields}


class PresetInputTests(unittest.TestCase):
    def test_preset_id_is_checked_and_never_reaches_the_engine(self):
        body = StationInput(**BODY, preset_id=PRESET)
        self.assertNotIn('preset_id', body.legacy_fields())
        self.assertNotIn('preset_id', body.format_options())
        # 같은 키로 다른 DJ를 골라 다시 보내면 다른 요청이다
        self.assertNotEqual(station_fingerprint(body), station_fingerprint(StationInput(**BODY)))
        for bad in ('dj_x', 'psn_' + '0' * 32, 'dj_' + 'A' * 32, ''):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                StationInput(**BODY, preset_id=bad)


class StationRemembersDjTests(unittest.IsolatedAsyncioTestCase):
    """방송을 만들면 쓴 DJ를 기억한다 — 기억 실패가 방송 생성을 막지 않는다."""

    async def asyncSetUp(self):
        self.app = create_app(Settings('127.0.0.1', 3000))
        default_runtime(self.app).hls = SimpleNamespace(ready=True)
        default_runtime(self.app).stations = SimpleNamespace(create=AsyncMock(return_value={
            'station_id': 'st_local_dev', 'status': 'preparing', 'owner_id': 'u1', 'generation': 'g1'}))
        self.app.state.redis = SimpleNamespace(mget=AsyncMock(return_value=[None]))
        self.remember = self.enterContext(patch.object(PersonaShelf, 'remember', AsyncMock(return_value=PRESET)))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()

    async def create(self, user, **fields):
        self.app.dependency_overrides[get_current_user] = lambda: user
        return await self.client.post('/api/stations', json=BODY | fields, headers={'Idempotency-Key': 'one'})

    async def test_remembers_the_dj_with_its_preset_and_generation(self):
        user = {'id': 'u1', 'kind': 'member'}
        self.assertEqual((await self.create(user, preset_id=PRESET)).status_code, 202)
        self.remember.assert_awaited_once_with(user, Persona(**PERSONA), PRESET, 'g1')

    async def test_test_broadcast_is_not_remembered(self):
        self.assertEqual((await self.create({'id': 'u1', 'kind': 'admin'}, test=True)).status_code, 202)
        self.remember.assert_not_awaited()

    async def test_failure_to_remember_still_opens_the_broadcast(self):
        for error in (RedisConnectionError('down'), TimeoutError(), ValueError('broken record')):
            self.remember.side_effect = error
            with self.subTest(error=error), self.assertLogs('app.stations', 'ERROR'):
                self.assertEqual((await self.create({'id': 'u1', 'kind': 'member'})).status_code, 202)


class PersonaApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_path_body_and_redis_errors(self):
        app = create_app(Settings('127.0.0.1', 3000))
        app.state.redis = SimpleNamespace(hgetall=AsyncMock(side_effect=RedisConnectionError('down')),
                                          hget=AsyncMock(side_effect=RedisConnectionError('down')),
                                          hdel=AsyncMock(side_effect=RedisConnectionError('down')))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            calls = (('GET', '/api/me/personas', None), ('PATCH', f'/api/me/personas/{PRESET}', {'persona': PERSONA}),
                     ('DELETE', f'/api/me/personas/{PRESET}', None))
            for method, path, body in calls:
                self.assertEqual((await client.request(method, path, json=body)).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: {'id': 'u1'}
            for method, path, body in calls:
                with self.subTest(method=method):
                    self.assertEqual((await client.request(method, path, json=body)).status_code, 503)
            for body in ({'persona': PERSONA | {'persona_id': 'psn_x'}}, {'persona': {**PERSONA, 'dj_name': ''}},
                         {'persona': PERSONA, 'extra': 1}):
                self.assertEqual((await client.patch(f'/api/me/personas/{PRESET}', json=body)).status_code, 422)
            self.assertEqual((await client.patch('/api/me/personas/dj_x', json={'persona': PERSONA})).status_code, 422)
            self.assertEqual((await client.delete('/api/me/personas/dj_x')).status_code, 422)
            # 로컬 개발은 화면과 API의 출처가 달라 PATCH도 CORS로 열어 둬야 한다
            preflight = await client.options(f'/api/me/personas/{PRESET}', headers={
                'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'PATCH',
                'Access-Control-Request-Headers': 'Content-Type, Authorization'})
            self.assertEqual(preflight.status_code, 200)
            self.assertIn('PATCH', preflight.headers['Access-Control-Allow-Methods'])


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class PersonaShelfRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.user = {'id': 'u_' + uuid.uuid4().hex, 'kind': 'member'}
        self.shelf = PersonaShelf(self.redis)

    async def asyncTearDown(self):
        await self.redis.delete(personas_key(self.user['id']))
        await self.redis.aclose()

    async def remember(self, persona=PERSONA, preset=None, generation=None, user=None):
        return await self.shelf.remember(user or self.user, Persona(**persona), preset, generation or uuid.uuid4().hex)

    async def test_same_dj_is_counted_not_duplicated(self):
        first = await self.remember()
        self.assertRegex(first, personas.PRESET_ID)
        self.assertEqual(await self.remember(), first)  # 내용이 같으면 같은 DJ
        other = await self.remember(edited(dj_name='한낮'))
        self.assertNotEqual(other, first)
        items = await self.shelf.list(self.user['id'])
        self.assertEqual([item['id'] for item in items], [other, first])  # 최근에 쓴 순서
        self.assertEqual(items[1]['use_count'], 2)
        self.assertNotIn('persona_id', items[1]['persona'])

    async def test_starting_from_a_saved_dj_keeps_the_edits(self):
        saved = await self.remember()
        again = await self.remember(edited(tone='밝은 반말'), preset=saved)
        self.assertEqual(again, saved)
        [item] = await self.shelf.list(self.user['id'])
        self.assertEqual((item['persona']['tone'], item['use_count']), ('밝은 반말', 2))
        # 그사이 지운 DJ로 시작했으면 새로 남긴다
        await self.shelf.delete(self.user['id'], saved)
        self.assertNotEqual(await self.remember(preset=saved), saved)

    async def test_replaying_the_same_broadcast_counts_once(self):
        first = await asyncio.gather(*(self.remember(generation='g1') for _ in range(4)))
        self.assertEqual(len(set(first)), 1)
        [item] = await self.shelf.list(self.user['id'])
        self.assertEqual(item['use_count'], 1)

    async def test_least_recently_used_dj_is_dropped_past_the_limit(self):
        with patch.object(personas, 'MAX_SAVED', 3):
            ids = [await self.remember(edited(dj_name=f'디제이{n}')) for n in range(3)]
            await self.remember(preset=ids[0], persona=edited(dj_name='디제이0'))  # 첫 DJ를 다시 쓴다
            newest = await self.remember(edited(dj_name='디제이3'))
        self.assertEqual({item['id'] for item in await self.shelf.list(self.user['id'])}, {ids[0], ids[2], newest})

    async def test_update_changes_content_only_and_delete_removes(self):
        saved = await self.remember()
        before = (await self.shelf.list(self.user['id']))[0]
        item = await self.shelf.update(self.user['id'], saved, Persona(**edited(concept='새벽 감성')))
        self.assertEqual(item['persona']['concept'], '새벽 감성')
        self.assertEqual({k: item[k] for k in ('last_used_at', 'use_count', 'created_at')},
                         {k: before[k] for k in ('last_used_at', 'use_count', 'created_at')})
        self.assertIsNone(await self.shelf.update(self.user['id'], PRESET, Persona(**PERSONA)))
        self.assertTrue(await self.shelf.delete(self.user['id'], saved))
        self.assertFalse(await self.shelf.delete(self.user['id'], saved))

    async def test_guest_djs_expire_with_the_guest(self):
        expires = int(time.time()) + 600
        guest = {'id': self.user['id'], 'kind': 'guest', 'expiresAt': expires}
        await self.remember(user=guest)
        self.assertEqual(await self.redis.expiretime(personas_key(guest['id'])), expires + 1)

    async def test_member_djs_do_not_expire(self):
        await self.remember()
        self.assertEqual(await self.redis.ttl(personas_key(self.user['id'])), -1)


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class PersonaRedisApiTests(unittest.IsolatedAsyncioTestCase):
    """방송 생성부터 마이페이지까지 실제 Redis로."""

    async def asyncSetUp(self):
        self.sid = 'st_persona_' + uuid.uuid4().hex
        self.user = {'id': 'u_' + uuid.uuid4().hex, 'kind': 'member'}
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.app = create_app(Settings('127.0.0.1', 3000, station_id=self.sid))
        self.app.state.redis = self.redis
        self.store = default_runtime(self.app).stations = StationStore(self.redis, self.sid)
        default_runtime(self.app).hls = SimpleNamespace(ready=True)
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()
        keys = [k async for k in self.redis.scan_iter(match=f'backend:{self.sid}:*')]
        keys += [k async for k in self.redis.scan_iter(match=f'engine:{self.sid}:*')]
        await self.redis.delete(personas_key(self.user['id']), *keys)
        for entry_id, fields in await self.redis.xrange('engine:control'):
            if fields.get('station_id') == self.sid:
                await self.redis.xdel('engine:control', entry_id)
        await self.redis.aclose()

    async def end_broadcast(self):
        record = json.loads(await self.redis.get(self.store.key))
        await self.redis.set(self.store.key, json.dumps(record | {'status': 'ended'}))

    async def saved(self):
        res = await self.client.get('/api/me/personas')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers['Cache-Control'], 'no-store')
        return res.json()['personas']

    async def test_broadcast_then_manage_in_my_page(self):
        self.assertEqual(await self.saved(), [])
        for _ in range(2):  # 같은 요청을 다시 보내도 한 번만 센다
            res = await self.client.post('/api/stations', json=BODY, headers={'Idempotency-Key': 'first'})
            self.assertEqual(res.status_code, 202, res.text)
        [dj] = await self.saved()
        self.assertEqual(set(dj), {'id', 'persona', 'created_at', 'last_used_at', 'use_count'})
        self.assertEqual((dj['persona']['dj_name'], dj['use_count']), ('새벽', 1))

        await self.end_broadcast()
        res = await self.client.post('/api/stations', json=BODY | {'preset_id': dj['id'], 'persona': edited(tone='밝은 반말')},
                                     headers={'Idempotency-Key': 'second'})
        self.assertEqual(res.status_code, 202, res.text)
        [again] = await self.saved()
        self.assertEqual((again['id'], again['use_count'], again['persona']['tone']), (dj['id'], 2, '밝은 반말'))

        res = await self.client.patch(f'/api/me/personas/{dj["id"]}', json={'persona': edited(dj_name='한밤')})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()['persona']['persona']['dj_name'], '한밤')
        self.assertEqual(res.json()['persona']['use_count'], 2)
        self.assertEqual((await self.client.patch(f'/api/me/personas/{PRESET}', json={'persona': PERSONA})).status_code, 404)

        self.assertEqual((await self.client.delete(f'/api/me/personas/{dj["id"]}')).status_code, 204)
        self.assertEqual((await self.client.delete(f'/api/me/personas/{dj["id"]}')).status_code, 404)
        self.assertEqual(await self.saved(), [])

    async def test_other_users_cannot_see_or_touch_my_djs(self):
        await self.client.post('/api/stations', json=BODY, headers={'Idempotency-Key': 'mine'})
        [dj] = await self.saved()
        self.app.dependency_overrides[get_current_user] = lambda: {'id': 'u_other_' + uuid.uuid4().hex}
        self.assertEqual(await self.saved(), [])
        self.assertEqual((await self.client.patch(f'/api/me/personas/{dj["id"]}', json={'persona': PERSONA})).status_code, 404)
        self.assertEqual((await self.client.delete(f'/api/me/personas/{dj["id"]}')).status_code, 404)
