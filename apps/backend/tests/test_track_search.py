import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.auth import get_current_user
from app.config import Settings
from app.main import create_app
from app import music
from app.music import search_candidates, TrackSearchInput
from app.station_runtime import default_runtime


def track(id='abcdefghijk', **changes):
    return {'info': dict(identifier=id, title='song', author='artist', length=240000,
                         isStream=False, sourceName='youtube') | changes}


class SearchFilterTests(unittest.TestCase):
    def test_filters_live_unknown_long_duplicate_and_untrusted_sources(self):
        valid = track()
        rows = [track(length=600001), track(isStream=True), track(length=0), track(sourceName='soundcloud'),
                track(id='../../x'), valid, valid, track(id='12345678901'), track(id='12345678902'), track(id='12345678903')]
        candidates = search_candidates({'loadType': 'search', 'data': rows}, 600)
        self.assertEqual(len(candidates), 3)
        self.assertEqual(candidates[0].url, 'https://www.youtube.com/watch?v=abcdefghijk')
        self.assertTrue(all(c.thumbnail_url.startswith('https://i.ytimg.com/') for c in candidates))

    def test_empty_and_invalid_service_result_and_query(self):
        self.assertEqual(search_candidates({'loadType': 'empty'}, 600), [])
        with self.assertRaises(ValueError):
            search_candidates({'loadType': 'error', 'data': {'message': 'private'}}, 600)
        for query in [' ', 'x' * 121]:
            with self.assertRaises(ValueError):
                TrackSearchInput(query=query)


class SearchApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_listener_search_never_enqueues_and_uses_internal_auth(self):
        app = create_app(Settings('127.0.0.1', 3000, lavalink_password='internal-test'))
        app.state.redis = SimpleNamespace(get=AsyncMock(return_value=json.dumps(dict(owner_id='owner', status='started'))))
        default_runtime(app).music = SimpleNamespace(enqueue=AsyncMock())
        path = '/api/stations/st_local_dev/tracks/search'
        upstream = AsyncMock()
        upstream.__aenter__.return_value = upstream
        upstream.get.return_value = httpx.Response(200, json={'loadType': 'search', 'data': [track()]})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 401)
            async def current_listener():
                return {'id': 'other'}
            app.dependency_overrides[get_current_user] = current_listener
            with patch('app.music.httpx.AsyncClient', return_value=upstream) as factory:
                response = await client.post(path, json={'query': '  가수 노래  '})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.json()['candidates']), 1)
                self.assertEqual(upstream.get.call_args.kwargs['params'], {'identifier': 'ytsearch:가수 노래'})
                self.assertEqual(upstream.get.call_args.kwargs['headers'], {'Authorization': 'internal-test'})
                self.assertFalse(factory.call_args.kwargs['follow_redirects'])
                self.assertNotIn('internal-test', response.text)
                default_runtime(app).music.enqueue.assert_not_awaited()
                upstream.get.side_effect = httpx.ReadTimeout('private')
                self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 504)
                upstream.get.side_effect = None
                upstream.get.return_value = httpx.Response(200, json={'loadType': 'error', 'data': {'message': 'private'}})
                error = await client.post(path, json={'query': 'song'})
                self.assertEqual(error.status_code, 502)
                self.assertNotIn('private', error.text)

    async def test_host_searches_before_a_broadcast_exists(self):
        """방송 만들기의 첫 노래 검색 (#346): 방송 기록을 읽지 않고, 방송을 만들 수 있는 계정만 쓴다."""
        app = create_app(Settings('127.0.0.1', 3000, lavalink_password='internal-test'))
        app.state.redis = SimpleNamespace(get=AsyncMock(side_effect=AssertionError('no station is read')))
        path = '/api/tracks/search'
        upstream = AsyncMock()
        upstream.__aenter__.return_value = upstream
        upstream.get.return_value = httpx.Response(200, json={'loadType': 'search', 'data': [track(), track(isStream=True)]})
        who = {'id': 'guest', 'kind': 'guest'}
        app.dependency_overrides[get_current_user] = lambda: who
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            with patch('app.music.httpx.AsyncClient', return_value=upstream):
                with patch('app.auth.GUESTS_CAN_BROADCAST', False):
                    self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 403)
                upstream.get.assert_not_awaited()
                for kind in ('member', 'admin', 'guest'):
                    with self.subTest(kind=kind):
                        who = {'id': 'host', 'kind': kind}
                        response = await client.post(path, json={'query': '  가수 노래  '})
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual([c['url'] for c in response.json()['candidates']],
                                         ['https://www.youtube.com/watch?v=abcdefghijk'])
                        self.assertEqual(upstream.get.call_args.kwargs['params'], {'identifier': 'ytsearch:가수 노래'})
                self.assertEqual((await client.post(path, json={'query': ' '})).status_code, 422)
                upstream.get.side_effect = httpx.ReadTimeout('private')
                self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 504)
            app.dependency_overrides.clear()
            self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 401)

    async def test_anyone_who_can_post_searches_a_song_for_a_board_post(self):
        """게시판 글의 듣고 싶은 곡 검색: 방송 기록을 읽지 않고, 게스트도 쓴다(게스트도 글을 쓴다)."""
        app = create_app(Settings('127.0.0.1', 3000, lavalink_password='internal-test'))
        app.state.redis = SimpleNamespace(get=AsyncMock(side_effect=AssertionError('no station is read')))
        path = '/api/board/tracks/search'
        upstream = AsyncMock()
        upstream.__aenter__.return_value = upstream
        upstream.get.return_value = httpx.Response(200, json={'loadType': 'search', 'data': [track(), track(isStream=True)]})
        who = None
        app.dependency_overrides[get_current_user] = lambda: who
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            with patch('app.music.httpx.AsyncClient', return_value=upstream):
                for kind in ('guest', 'member', 'admin'):
                    with self.subTest(kind=kind):
                        who = {'id': 'writer', 'kind': kind}
                        response = await client.post(path, json={'query': '  가수 노래  '})
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual([c['url'] for c in response.json()['candidates']],
                                         ['https://www.youtube.com/watch?v=abcdefghijk'])
                        self.assertEqual(upstream.get.call_args.kwargs['params'], {'identifier': 'ytsearch:가수 노래'})
                        self.assertEqual(upstream.get.call_args.kwargs['headers'], {'Authorization': 'internal-test'})
                for query in (' ', 'x' * 121):
                    self.assertEqual((await client.post(path, json={'query': query})).status_code, 422)
                upstream.get.side_effect = httpx.ReadTimeout('private')
                self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 504)
            app.dependency_overrides.clear()
            self.assertEqual((await client.post(path, json={'query': 'song'})).status_code, 401)

    async def test_board_song_search_is_unavailable_without_the_search_service(self):
        app = create_app(Settings('127.0.0.1', 3000))
        app.dependency_overrides[get_current_user] = lambda: {'id': 'writer', 'kind': 'guest'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.post('/api/board/tracks/search', json={'query': 'song'})).status_code, 503)

    async def test_searches_are_limited_per_user_across_all_three_searches(self):
        app = create_app(Settings('127.0.0.1', 3000, lavalink_password='internal-test'))
        app.state.redis = SimpleNamespace(get=AsyncMock(return_value=json.dumps(dict(owner_id='owner', status='started'))))
        app.state.runtimes = {'st_local_dev': SimpleNamespace()}
        upstream = AsyncMock()
        upstream.__aenter__.return_value = upstream
        upstream.get.return_value = httpx.Response(200, json={'loadType': 'search', 'data': [track()]})
        paths = ['/api/board/tracks/search', '/api/tracks/search', '/api/stations/st_local_dev/tracks/search']
        who = {'id': 'one', 'kind': 'member'}
        app.dependency_overrides[get_current_user] = lambda: who
        clock = [1000.0]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            with patch('app.music.httpx.AsyncClient', return_value=upstream), \
                    patch('app.music.station_runtime', return_value=SimpleNamespace()), \
                    patch('app.music.time.monotonic', side_effect=lambda: clock[0]):
                for index in range(music.SEARCH_LIMIT):
                    clock[0] += 1
                    response = await client.post(paths[index % 3], json={'query': 'song'})
                    self.assertEqual(response.status_code, 200, index)
                # 한도를 넘으면 세 곳 모두 검색하지 않고 거절한다
                for path in paths:
                    response = await client.post(path, json={'query': 'song'})
                    self.assertEqual((response.status_code, response.json()['detail']['code']), (429, 'search_limit'))
                    self.assertGreaterEqual(int(response.headers['Retry-After']), 1)
                self.assertEqual(upstream.get.await_count, music.SEARCH_LIMIT)
                # 다른 사용자는 따로 센다
                who = {'id': 'two', 'kind': 'guest'}
                self.assertEqual((await client.post(paths[0], json={'query': 'song'})).status_code, 200)
                # 창이 지나면 다시 된다. 거절된 요청은 세지 않는다
                who = {'id': 'one', 'kind': 'member'}
                clock[0] += music.SEARCH_WINDOW_SEC - music.SEARCH_LIMIT + 2
                self.assertEqual((await client.post(paths[0], json={'query': 'song'})).status_code, 200)
                self.assertEqual((await client.post(paths[0], json={'query': 'song'})).status_code, 429)
                # 잘못된 검색어(422)는 세지 않는다
                who = {'id': 'three', 'kind': 'member'}
                for _ in range(music.SEARCH_LIMIT + 2):
                    self.assertEqual((await client.post(paths[0], json={'query': ' '})).status_code, 422)
                self.assertEqual((await client.post(paths[0], json={'query': 'song'})).status_code, 200)

    def test_old_search_records_are_swept(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        with patch('app.music.time.monotonic', return_value=0.0):
            for index in range(music.SEARCH_GUARD_SWEEP + 1):
                music.limit_searches(request, {'id': f'guest-{index}'})
        with patch('app.music.time.monotonic', return_value=music.SEARCH_WINDOW_SEC + 1):
            music.limit_searches(request, {'id': 'new'})
        self.assertEqual(list(request.app.state.search_guard), ['new'])

    async def test_search_before_a_broadcast_is_unavailable_without_the_search_service(self):
        app = create_app(Settings('127.0.0.1', 3000))
        app.dependency_overrides[get_current_user] = lambda: {'id': 'host', 'kind': 'member'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.post('/api/tracks/search', json={'query': 'song'})).status_code, 503)
