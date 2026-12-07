"""곡을 받을 때 HLS 조각까지 미리 만들어 둔다 (#427).

송출기는 곡 전체를 인코딩한 뒤에야 첫 조각을 내보낸다. 4분 곡이 약 15초 걸려, 방송을 시작하면 첫 곡이 들리기까지
23초 무음이 났다. 미리 만든 조각이 있으면 송출기는 ffmpeg를 다시 돌리지 않는다.
"""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.config import Settings
from app.first_song import prepare_first_song
from app.music import MusicService
from app.streaming import hls
from app.streaming.hls import HlsPublisher, pre_encode, pre_encoded, pre_encoded_dir

FFMPEG = os.environ.get('ONAIR_FFMPEG')


def settings(root, **overrides):
    values = {'hls_dir': root / 'hls', 'ffmpeg': FFMPEG or 'ffmpeg', 'hls_enabled': True, **overrides}
    return Settings('127.0.0.1', 3000, **values)


async def make_song(config, path: Path, seconds: float = 9.3) -> Path:
    process = await asyncio.create_subprocess_exec(
        config.ffmpeg, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100',
        '-t', str(seconds), str(path))
    assert await process.wait() == 0
    return path


@unittest.skipUnless(FFMPEG, 'Set ONAIR_FFMPEG for real audio encoding tests')
class PreEncodeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = settings(self.root)
        self.song = await make_song(self.config, self.root / 'song.mp3')
        self.publisher = HlsPublisher(None, self.config)
        self.publisher.directory.mkdir(parents=True)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_publisher_uses_pre_encoded_chunks_without_running_ffmpeg(self):
        fresh = await self.publisher.encode(self.song, song=True)  # 지금처럼 그 자리에서 인코딩한 것
        self.assertTrue(await pre_encode(self.config, self.song))
        self.assertTrue(await pre_encode(self.config, self.song), '이미 있으면 다시 만들지 않는다')
        with patch.object(hls.asyncio, 'create_subprocess_exec', AsyncMock(side_effect=AssertionError('ffmpeg'))):
            cached = await self.publisher.encode(self.song, song=True)
            again = await self.publisher.encode(self.song, song=True)  # 플레이리스트를 다시 돌 때 — 같은 조각을 또 쓴다
        self.assertEqual([d for _, d in cached], [d for _, d in fresh])
        self.assertNotEqual({n for n, _ in cached}, {n for n, _ in again}, '송출할 때마다 새 이름으로 복사한다')
        for name, _ in cached + again:
            self.assertTrue((self.publisher.directory / name).is_file())
        self.assertTrue((pre_encoded_dir(self.song) / 'local.m3u8').is_file(), '미리 만든 것은 그대로 둔다')
        # 음성 멘트처럼 미리 만들지 않은 음원과 배경음을 깐 멘트는 지금처럼 인코딩한다
        speech = await make_song(self.config, self.root / 'speech.wav', 2.5)
        self.assertIsNone(pre_encoded(self.config, speech))
        self.assertEqual(len(await self.publisher.encode(speech)), 2)

    async def test_pre_encoded_chunks_are_not_used_after_the_settings_or_audio_change(self):
        self.assertTrue(await pre_encode(self.config, self.song))
        other = settings(self.root, hls_segment_seconds=4)
        self.assertIsNone(pre_encoded(other, self.song), '조각 길이가 바뀌었다')
        self.assertFalse(await pre_encode(other, self.song), '맞지 않는 폴더는 지우지 않는다 — 송출기가 읽고 있을 수 있다')
        self.assertTrue((pre_encoded_dir(self.song) / 'local.m3u8').is_file())
        await make_song(self.config, self.song, 5.0)
        self.assertIsNone(pre_encoded(self.config, self.song), '음원이 바뀌었다')

    async def test_unusable_pre_encoded_chunks_fall_back_to_encoding(self):
        self.assertTrue(await pre_encode(self.config, self.song))
        for chunk in pre_encoded_dir(self.song).glob('*.ts'):
            chunk.unlink()
        chunks = await self.publisher.encode(self.song, song=True)
        self.assertEqual(len(chunks), 5)  # 2+2+2+2+1.3 — 그 자리에서 다시 인코딩했다

    async def test_songs_lose_their_leading_silence_and_speech_does_not(self):
        """곡 앞 무음은 자른다 (2026-12-07: 곡 소개 뒤 텀). 미리 만들어도, 그 자리에서 만들어도 같다."""
        quiet = self.root / 'quiet.mp3'
        process = await asyncio.create_subprocess_exec(
            self.config.ffmpeg, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo:d=0.7',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100:duration=3',
            '-filter_complex', '[0:a][1:a]concat=n=2:v=0:a=1', str(quiet))
        self.assertEqual(await process.wait(), 0)
        total = lambda chunks: sum(d for _, d in chunks)
        as_song = total(await self.publisher.encode(quiet, song=True))
        as_speech = total(await self.publisher.encode(quiet))
        self.assertAlmostEqual(as_speech, 3.7, delta=0.1)
        self.assertAlmostEqual(as_song, 3.05, delta=0.1, msg='0.05초만 남기고 앞 무음 0.7초를 뺀다')
        self.assertTrue(await pre_encode(self.config, quiet))
        self.assertAlmostEqual(total(await self.publisher.encode(quiet, song=True)), as_song, delta=0.01)

    async def test_failed_pre_encode_leaves_nothing_behind(self):
        broken = self.root / 'broken.mp3'
        broken.write_bytes(b'not audio')
        with self.assertRaises(ValueError):
            await pre_encode(self.config, broken)
        self.assertFalse(pre_encoded_dir(broken).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('broken.mp3.hls')], [])


class MusicServicePreEncodeTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_and_disabled_hls_never_reach_the_caller(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            music = MusicService(None, settings(root, ffmpeg=str(root / 'missing-ffmpeg')))
            missing = root / 'song.mp3'
            missing.write_bytes(b'x')
            self.assertFalse(await music.pre_encode(missing))
            off = MusicService(None, settings(root, hls_enabled=False))
            with patch.object(hls, 'pre_encode', AsyncMock()) as called:
                self.assertFalse(await off.pre_encode(missing))
                off.pre_encode_later(missing)
            called.assert_not_awaited()
            self.assertEqual(off.encodes, set())

    async def test_first_song_is_pre_encoded_before_the_room_is_released(self):
        order = []
        audio = Path('song.mp3')
        music = SimpleNamespace(lock=asyncio.Lock(),
                                prepare=AsyncMock(return_value=(audio, {'track_ref': 'yt:abcdefghijk', 'title': 't',
                                                                        'artist': 'a', 'duration_ms': 1000})),
                                pre_encode=AsyncMock(side_effect=lambda path: order.append(('encode', path))))
        state = SimpleNamespace(music=music, redis=None, settings=SimpleNamespace(station_id='st'))
        store = SimpleNamespace(release=AsyncMock(side_effect=lambda *a: order.append(('release', a[1]['title']))))
        with patch('app.first_song.StationStore', return_value=store):
            await prepare_first_song(state, {'generation': 'g1', 'owner_id': 'u1',
                                             'first_song_url': 'https://youtu.be/abcdefghijk'})
        self.assertEqual(order, [('encode', audio), ('release', 't')])

    async def test_first_song_without_audio_is_not_pre_encoded(self):
        music = SimpleNamespace(lock=asyncio.Lock(), prepare=AsyncMock(side_effect=RuntimeError('blocked')),
                                pre_encode=AsyncMock())
        state = SimpleNamespace(music=music, redis=None, settings=SimpleNamespace(station_id='st'))
        store = SimpleNamespace(release=AsyncMock())
        with patch('app.first_song.StationStore', return_value=store):
            await prepare_first_song(state, {'generation': 'g1', 'owner_id': 'u1',
                                             'first_song_url': 'https://youtu.be/abcdefghijk'})
        music.pre_encode.assert_not_awaited()
        store.release.assert_awaited_once_with('g1', None)
