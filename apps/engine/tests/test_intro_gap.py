"""곡 소개 멘트와 곡 사이의 텀을 없앤다.

2026-12-07 서버 녹음: 멘트 끝 쉬는 시간(pause_ms 700)과 TTS 끝 무음(약 0.3초)이 곡 앞에 그대로 남아,
곡 파일 앞 무음까지 더해 멘트가 끝나고 1.5~2초 뒤에야 곡이 나왔다. 곡 소개 멘트만 끝 무음을 잘라낸다.
"""
import array
import asyncio
import os
import wave

from onair_engine.domain import GenerationJob, Material, Script
from onair_engine.pipeline.tts import INTRO_TAIL_MS, trim_trailing_silence
from test_scheduler import _engine

RATE = 24000


def _write(path, voice_ms, silence_ms, channels=1):
    """voice_ms 동안 소리, 그 뒤 silence_ms 동안 무음인 16비트 WAV."""
    voice = array.array("h", [3000, -3000] * (RATE * voice_ms // 1000 // 2 * channels))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(voice.tobytes() + b"\x00\x00" * channels * (RATE * silence_ms // 1000))


def _ms(path):
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() * 1000 // audio.getframerate()


def test_trailing_silence_is_cut_to_a_short_tail(tmp_path):
    for channels in (1, 2):
        path = tmp_path / f"intro{channels}.wav"
        _write(path, 2000, 1000, channels)
        assert trim_trailing_silence(path) == 2000 + INTRO_TAIL_MS
        assert _ms(path) == 2000 + INTRO_TAIL_MS
        assert not [p for p in os.listdir(tmp_path) if ".trim" in p]


def test_trim_leaves_files_it_cannot_or_need_not_cut(tmp_path):
    short = tmp_path / "short.wav"
    _write(short, 2000, 50)  # 남길 길이보다 짧은 무음
    silent = tmp_path / "silent.wav"
    _write(silent, 0, 1000)  # 전부 무음
    mp3 = tmp_path / "seg.mp3"
    mp3.write_bytes(b"ID3not-a-wave-file")
    assert [trim_trailing_silence(p) for p in (short, silent, mp3)] == [None, None, None]
    assert (_ms(short), _ms(silent), mp3.read_bytes()) == (2050, 1000, b"ID3not-a-wave-file")


def test_trim_does_not_touch_the_cached_file_behind_a_hard_link(tmp_path):
    cached = tmp_path / "cache.wav"
    _write(cached, 1000, 1000)
    published = tmp_path / "seg.wav"
    os.link(cached, published)
    trim_trailing_silence(published)
    assert (_ms(cached), _ms(published)) == (2000, 1000 + INTRO_TAIL_MS)


class ToneTts:
    """소리 1초 뒤에 무음 1초(쉬는 시간·TTS 끝 무음)를 붙인 WAV를 낸다."""

    file_ext = ".wav"
    cache_namespace = "tone"

    async def synthesize(self, text, out_path):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _write(out_path, 1000, 1000)
        return 2000


def test_only_track_intros_lose_their_trailing_pause(tmp_path):
    engine, _ = _engine(tmp_path)
    pipeline = engine.scheduler.pipeline
    pipeline.tts = ToneTts()
    pipeline._log = lambda *args: None
    track = {"track_ref": "trk_1", "title": "곡", "artist": "가수"}
    intro = GenerationJob(job_id="a", corner_type="music", step="intro", material=Material(track=track))
    talk = GenerationJob(job_id="b", corner_type="topic_talk", step="talk", material=Material())
    dummy = GenerationJob(job_id="c", corner_type="music", step="intro",
                          material=Material(track=dict(track, dummy=True)))

    async def voice(job):
        return await pipeline._voice(job, Script(text="다음 곡 들려드릴게요."), 0.0)

    subs = [asyncio.run(voice(job)) for job in (intro, talk, dummy)]
    assert [s.music_ref for s in subs] == ["trk_1", None, None]
    assert [s.duration_ms for s in subs] == [1000 + INTRO_TAIL_MS, 2000, 2000], \
        "곡 소개만 자르고, 길이도 잘라낸 만큼 줄여 보낸다. 실제로 틀 곡이 없는 더미 곡 소개는 두지 않는다"
    for sub in subs:
        assert _ms(engine.scheduler.pipeline.audio_root / sub.audio_ref) == sub.duration_ms
