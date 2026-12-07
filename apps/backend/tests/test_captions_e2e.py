"""자막 관통 검사 (#435) — 실제 엔진 편성·생성 파이프라인(더미 LLM·TTS)이 쓴 대본이 Redis와 백엔드 송출을 거쳐
GET /api/stations/{id}/captions까지 나오는지 본다.

세그먼트를 테스트에서 손으로 만들지 않는다. 백엔드만 대본을 받게 만들고 엔진은 싣지 않아 운영에서 자막이
뜨지 않았던 일이 있다 — 엔진과 백엔드 어느 한쪽이 계약에서 벗어나면 여기서 깨진다."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler
import uuid

from redis import Redis

SEGMENTS = 4  # 오프닝 글루와 멘트 몇 개 — 대본이 실린 멘트가 적어도 하나는 나온다
DEADLINE_SEC = 60


@unittest.skipUnless(os.environ.get('ONAIR_INTEGRATION_TEST') == '1'
                     and os.environ.get('ONAIR_FFMPEG'), 'Requires local Redis, engine and FFmpeg')
class CaptionE2ETests(unittest.TestCase):
    def test_engine_script_reaches_listener_captions(self):
        import onair_engine
        from onair_engine.domain import StationConfig, StationProfile
        from onair_engine.engine import EngineSettings, StationEngine
        from onair_engine.transport import RedisTransport

        station = 'st_e2e_cap_' + uuid.uuid4().hex
        redis_url = 'redis://127.0.0.1:6379/0'
        redis = Redis.from_url(redis_url, decode_responses=True)
        self.addCleanup(redis.close)
        redis.ping()

        def clean_keys():
            for pattern in [f'engine:{station}:*', f'backend:{station}:*']:
                keys = list(redis.scan_iter(match=pattern))
                if keys:
                    redis.delete(*keys)
        self.addCleanup(clean_keys)
        engine_root = Path(onair_engine.__file__).resolve().parents[2]  # apps/engine
        client = build_opener(ProxyHandler({}))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sent = []

            class Recording(RedisTransport):
                async def publish_segment(self, sub):
                    sent.append(sub)
                    await super().publish_segment(sub)

            # 1. 엔진 — 운영과 같은 계약 v2로, 실제 편성·대본·합성 경로를 거쳐 Redis로 보낸다
            async def broadcast():
                transport = Recording(redis_url, station, contract_version=2)
                settings = EngineSettings(
                    audio_dir=root, sqlite_path=root / 'metrics.sqlite',
                    safety_rules_path=engine_root / 'config' / 'safety_rules.yaml',
                    chat_rules_path=engine_root / 'config' / 'chat_rules.yaml',
                    news_feeds_path=engine_root / 'config' / 'news_feeds.yaml',
                    formats_dir=engine_root / 'config' / 'formats', target_buffer_sec=1e9, contract_version=2)
                profile = StationProfile(dj_name='고요', tone='차분한 존댓말', concept='자막 관통 검사')
                engine = StationEngine(StationConfig(station_id=station, profile=profile, broadcast_minutes=30),
                                       settings, transport)
                try:
                    await engine.scheduler.run(asyncio.Event(), max_segments=SEGMENTS)
                finally:
                    engine.telemetry.close()
                    await transport.close()
            asyncio.run(broadcast())
            scripts = {sub.id: getattr(sub, 'text', None) for sub in sent if sub.kind != 'music'}
            self.assertTrue(scripts, 'Engine sent no spoken segments')
            self.assertTrue(any(scripts.values()), f'Engine sent segments without scripts: {list(scripts)}')

            # 2. 백엔드 — 별도 프로세스로 띄워 엔진 이벤트를 소비하고 HLS를 낸다
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            base = f'http://127.0.0.1:{port}'

            def get(path):
                with client.open(base + path, timeout=3) as response:
                    return json.loads(response.read())
            server = subprocess.Popen([sys.executable, '-m', 'app'],
                cwd=Path(__file__).resolve().parents[1], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=dict(os.environ, HOST='127.0.0.1', PORT=str(port),
                    ONAIR_REDIS_URL=redis_url, ONAIR_STATION_ID=station, ONAIR_FALLBACK_MODE='silence',
                    ONAIR_AUDIO_DIR=str(root), ONAIR_HLS_DIR=str(root / 'hls'), ONAIR_HLS_ENABLED='1'))
            try:
                # 3. 청취 화면이 묻는 API — 송출을 시작한 멘트의 대본이 엔진이 쓴 글 그대로 나와야 한다
                captions = []
                deadline = time.monotonic() + DEADLINE_SEC
                while time.monotonic() < deadline and not captions:
                    self.assertIsNone(server.poll(), 'Backend exited during broadcast')
                    try:
                        captions = get(f'/api/stations/{station}/captions')['captions']
                    except (HTTPError, URLError, ConnectionError):
                        pass
                    if not captions:
                        time.sleep(0.3)
                self.assertTrue(captions, 'No captions reached the listener API')
                for caption in captions:
                    self.assertIn(caption['segmentId'], scripts, 'Caption for a segment the engine did not send')
                    self.assertEqual(caption['text'], scripts[caption['segmentId']])
                    self.assertGreater(caption['durationMs'], 0)
                    # startedAt은 첫 조각의 PROGRAM-DATE-TIME — 지금 + 송출 지연 근처다
                    self.assertLess(abs(caption['startedAt'] - time.time()), 120)
                self.assertEqual(redis.xpending(f'engine:{station}:out', 'backend')['pending'], 0,
                                 'Backend left engine events unacknowledged')
            finally:
                if os.name == 'nt' and server.poll() is None:
                    # Windows venv Python launches a child interpreter; terminate the entire test tree.
                    subprocess.run(['taskkill', '/PID', str(server.pid), '/T', '/F'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                elif server.poll() is None:
                    server.terminate()
                server.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
