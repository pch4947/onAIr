"""방송 상태별로 받는 요청 — 마지막 곡이 나가는 동안(draining)에는 채팅만 받는다 (#394)."""
import json
import os
import unittest
import uuid

from fastapi import HTTPException
from redis.asyncio import Redis

from app.requests import RequestStore


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1', 'Requires Redis')
class RequestGateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.station = 'st_gate_' + uuid.uuid4().hex
        self.prefix = f'backend:{self.station}'
        self.redis = Redis.from_url('redis://127.0.0.1:6379/15', decode_responses=True)
        self.store = RequestStore(self.redis, self.station)

    async def asyncTearDown(self):
        keys = []
        for pattern in (f'{self.prefix}:*', f'engine:{self.station}:*'):
            keys += [k async for k in self.redis.scan_iter(match=pattern)]
        if keys:
            await self.redis.delete(*keys)
        await self.redis.aclose()

    async def set_station(self, status):
        await self.redis.set(self.prefix + ':station', json.dumps({'status': status, 'created_at': 0}))

    async def create(self, kind):
        return await self.store.create('안녕하세요', 'u1', kind, listener_name='청취자')

    async def assert_refused(self, kind):
        with self.assertRaises(HTTPException) as caught:
            await self.create(kind)
        self.assertEqual(caught.exception.status_code, 409)

    async def test_started_takes_every_kind(self):
        await self.set_station('started')
        for kind in ('story', 'message', 'song_request'):
            with self.subTest(kind=kind):
                self.assertEqual((await self.create(kind))['status'], 'requested')

    async def test_draining_takes_only_chat(self):
        """엔딩 곡이 나가는 동안 채팅은 받고, 사연·신청곡은 읽을 코너도 틀 곡도 없어 받지 않는다."""
        await self.set_station('draining')
        entry = await self.create('story')
        self.assertEqual((entry['kind'], entry['status']), ('story', 'requested'))
        self.assertEqual(await self.redis.hlen(self.prefix + ':requests'), 1)
        for kind in ('message', 'song_request'):
            with self.subTest(kind=kind):
                await self.assert_refused(kind)
        # 거절한 것은 아무것도 남기지 않는다
        self.assertEqual(await self.redis.hlen(self.prefix + ':requests'), 1)

    async def test_other_states_take_nothing(self):
        for status in ('preparing', 'stopping', 'cleaning', 'ended', 'rejected'):
            await self.set_station(status)
            for kind in ('story', 'message', 'song_request'):
                with self.subTest(status=status, kind=kind):
                    await self.assert_refused(kind)
        self.assertEqual(await self.redis.hlen(self.prefix + ':requests'), 0)


if __name__ == '__main__':
    unittest.main()
