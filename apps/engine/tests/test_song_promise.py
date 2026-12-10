"""DJ가 청취자를 "너"라고 부르거나, 나가지 않을 곡을 예고하지 않게 한다 (T-033)."""
import asyncio

from onair_engine.corners.base import CASUAL_ADDRESS_RULE, system_prompt
from onair_engine.corners.steps import (
    LONG_STEP,
    NO_SONG_PROMISE_RULE,
    SONG_CHANGED_RULE,
    build_prompt,
)
from onair_engine.domain import ListenerRequest, Material, StationProfile
from test_format_switch import _switchable_engine, _until

CASUAL = StationProfile(dj_name="무도키즈", tone="크고 빠른 반말", concept="추억 라디오")
FIRST = {"track_ref": "yt_first", "title": "Supersonic", "artist": "프로미스나인", "duration_ms": 180_000}
REQUEST = {"track_ref": "yt_request", "title": "I DO ME", "artist": "키키", "duration_ms": 180_000}


def test_only_casual_djs_are_told_how_to_address_listeners():
    assert CASUAL_ADDRESS_RULE in system_prompt(CASUAL)
    polite = StationProfile(dj_name="새벽", tone="차분한 존댓말", concept="심야 라디오")
    assert CASUAL_ADDRESS_RULE not in system_prompt(polite)


def test_no_song_is_promised_where_the_next_song_is_unknown():
    letter = Material(items=[{"nickname": "인턴", "body": "가요제 곡 하나 틀어 주세요!"}])
    for step in ("story", "text_read", LONG_STEP):
        assert NO_SONG_PROMISE_RULE in build_prompt(step, letter, CASUAL).user
    chat = [ListenerRequest(request_id="r1", kind="chat", body="냉면 틀어 줘", requester_ref="u1", received_at=0.0)]
    assert NO_SONG_PROMISE_RULE in build_prompt("talk", Material(topic="가요제", quotes=chat), CASUAL).user
    assert NO_SONG_PROMISE_RULE not in build_prompt("talk", Material(topic="가요제"), CASUAL).user
    assert NO_SONG_PROMISE_RULE not in build_prompt("music_intro", Material(track=FIRST, quotes=chat), CASUAL).user


def _intro_after_artist_talk(tmp_path, *, replace: bool, fail: bool = False) -> str:
    """음악 형식의 아티스트 이야기가 FIRST를 예고한 뒤, replace면 신청곡이 끼어든다. 곡 소개의 지시문을 돌려준다."""
    engine, _, pipeline = _switchable_engine(tmp_path, lambda job: job.step == "artist_talk", corners=["topic_talk"])
    if fail:
        run_job = pipeline.run

        async def failing(job):
            result = await run_job(job)
            return None if job.step == "artist_talk" else result

        pipeline.run = failing

    async def scenario():
        run = asyncio.create_task(engine.run())
        await _until(lambda: pipeline.jobs, "첫 멘트 생성")
        engine.tracks.queue(FIRST)
        assert engine.on_format_changed({"format": "music"})
        await _until(lambda: any(job.step == "artist_talk" for job in pipeline.jobs), "아티스트 이야기 생성")
        if replace:
            engine.tracks.queue(REQUEST)
        pipeline.open.set()

        def intro():
            return next((job for job in pipeline.jobs if job.step == "music_intro" and job.corner_type == "artist_talk"),
                        None)

        await _until(intro, "곡 소개 생성")
        job = intro()
        engine.stop()
        await run
        return job

    job = asyncio.run(scenario())
    assert job.material.track["track_ref"] == (REQUEST if replace else FIRST)["track_ref"]
    return build_prompt("music_intro", job.material, CASUAL).user


def test_intro_says_so_when_a_request_takes_the_promised_place(tmp_path):
    prompt = _intro_after_artist_talk(tmp_path, replace=True)
    assert SONG_CHANGED_RULE in prompt and "프로미스나인" in prompt


def test_intro_is_unchanged_when_the_promised_song_plays(tmp_path):
    assert SONG_CHANGED_RULE not in _intro_after_artist_talk(tmp_path, replace=False)


def test_nothing_to_correct_when_the_promise_never_aired(tmp_path):
    assert SONG_CHANGED_RULE not in _intro_after_artist_talk(tmp_path, replace=True, fail=True)
