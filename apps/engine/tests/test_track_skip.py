"""청취자 투표로 지금 나오는 곡을 넘긴다 (계약 3.4절 track.skip, #405).

백엔드는 곡 뒤 멘트가 대기열에 오면 곡을 끊는다. 엔진은 곡이 끝나기 30초 전까지 기다리지 않고 곡 뒤 멘트를 바로
만들고, 그 멘트는 청취자들이 곡을 넘겼다는 것을 안다.
"""
import asyncio
import time

from onair_engine.corners.steps import (
    PREV_TRACK,
    SKIPPED_RULE,
    SKIPPED_THEN_RULE,
    SONG_BACK,
    SONG_BACK_ANNOUNCE_RULE,
    SONG_BACK_MARKER,
    SONG_TALK_RULE,
    build_prompt,
)
from onair_engine.domain import ABOUT_SONG
from onair_engine.inputs.on_air import OnAirTimeline
from onair_engine.manager import EngineManager
from onair_engine.scenario.spec import ControlSpec, ExpectSpec
from test_late_reactions import _chat, _opener
from test_listener_talk import TRACK
from test_scheduler import PROFILE, _engine
from test_song_segments import IMPRESSION, _intro, _next, _scheduler


def _playing(scheduler, track_ref: str = TRACK["track_ref"], *, left_sec: float = 120.0):
    """곡 소개가 나갔고 곡이 left_sec 남았다 — 백엔드가 곡 시작을 알려 왔다."""
    intro = _intro(scheduler, track_ref=track_ref)
    now = time.time()
    started = now - (TRACK["duration_ms"] / 1000 - left_sec)
    scheduler.timeline.append("seg_intro", intro.anchor, 5000, started - 5, track_ref=track_ref,
                              track_ms=TRACK["duration_ms"])
    scheduler.on_track_started(track_ref, started)
    scheduler._started_at = now - 600
    return intro


def test_timeline_cuts_the_playing_song_and_pulls_what_comes_after():
    timeline = OnAirTimeline()
    now = time.time()
    song = timeline.new_anchor("track:1", "track", [])
    timeline.append("seg_intro", song, 5000, now - 105, track_ref="yt:a", track_ms=200_000, track="새벽 버스")
    timeline.append("seg_next", timeline.new_anchor("talk:2", "talk", []), 10_000, now)
    assert timeline.cut_track("yt:other", now) is None, "모르는 곡"
    anchor, cut, name, segment_id = timeline.cut_track("yt:a", now)
    assert anchor is song and name == "새벽 버스" and segment_id == "seg_intro"
    assert abs(cut - 100) < 0.5, "곡은 100초 남아 있었다"
    assert abs(timeline.track_end(song.id) - now) < 0.5, "곡이 지금 끝났다"
    assert abs(timeline._entries[-1].start - now) < 0.5, "뒤의 멘트는 곡이 끝나는 대로 나간다"
    assert timeline.cut_track("yt:a", now + 1) is None, "이미 끝난 곡은 다시 넘기지 않는다 (재전달)"


def test_skip_makes_the_ment_after_the_song_now(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    scheduler.target_buffer_sec = 30
    intro = _playing(scheduler)
    scheduler._last_chat_at = time.time()  # 듣는 사람이 있다 — 곡 뒤 멘트를 곡이 끝나 갈 때까지 미룬다
    scheduler.report_backpressure(125_000, "normal", at=time.time())  # 곡의 나머지 120초 + 앞에 남은 것
    ctx = scheduler._snapshot()
    assert ctx.generated_buffer_sec > 100 and scheduler._waits_for_song(ctx.now, ctx), "곡이 한창이다"
    produced = scheduler._produced_ms

    _, cut = scheduler.on_track_skip(TRACK["track_ref"])
    assert abs(cut - 120) < 1 and abs(produced - scheduler._produced_ms - cut * 1000) < 10, \
        "남은 길이를 버린 세그먼트처럼 뺀다 — 방송 시간 계산에서도 빠진다"
    ctx = scheduler._snapshot()
    assert ctx.generated_buffer_sec < 10, "백엔드가 아직 끊지 않았어도 곡의 나머지는 버퍼가 아니다"
    assert not scheduler._waits_for_song(ctx.now, ctx), "곡 뒤 멘트를 바로 만든다"

    # 끊기 전에 온 보고에도 곡의 나머지가 들어 있다 — 다시 더하지 않는다
    scheduler.report_backpressure(115_000, "normal", at=time.time())
    assert scheduler._snapshot().generated_buffer_sec < 10
    # 곡 뒤의 것이 들리기 시작했다 — 끊겼다. 그 뒤의 보고는 그대로 쓴다
    scheduler.on_segment_started("seg_intro", time.time())
    assert scheduler._skip_pending is not None, "곡 소개의 재전달은 끊긴 것이 아니다"
    scheduler.on_segment_started("seg_wrap", time.time())
    assert scheduler._skip_pending is None
    scheduler.report_backpressure(20_000, "normal", at=time.time())
    assert abs(scheduler._snapshot().generated_buffer_sec - 20) < 1
    assert scheduler.on_track_skip(TRACK["track_ref"]) is None, "재전달 — 이미 넘겼다"
    assert intro.anchor.id == scheduler._skipped[0]


def test_wrap_up_after_a_skipped_song_says_so_and_skips_the_song_talk(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]
    intro = _playing(scheduler)
    scheduler.pool.add(_chat(IMPRESSION, "song", about=ABOUT_SONG, anchor_id=intro.anchor.id))
    scheduler.on_track_skip(TRACK["track_ref"])
    _, job = _next(scheduler)
    assert job.step == SONG_BACK and job.material.extra.get("skipped") is True
    user = build_prompt(job.step, job.material, PROFILE).user
    for part in (SONG_BACK_MARKER, SKIPPED_RULE.format(first="첫 문장은"), SKIPPED_THEN_RULE,
                 f'<data label="{PREV_TRACK}">', TRACK["title"], IMPRESSION):
        assert part in user, part
    assert SONG_TALK_RULE not in user and SONG_BACK_ANNOUNCE_RULE not in user, "넘긴 곡의 감상은 말하지 않는다"
    assert scheduler._skipped is None, "넘겼다는 것은 곡 뒤 첫 멘트 하나만 말한다"


def test_talk_after_a_skipped_song_says_so_without_song_segments(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, corners=["topic_talk"], topic="겨울 간식")
    scheduler = engine.scheduler
    _playing(scheduler)
    scheduler.on_track_skip(TRACK["track_ref"])
    opener = _opener(scheduler, after_song=True)
    assert opener.material.extra.get("skipped") is True
    user = build_prompt(opener.step, opener.material, PROFILE).user
    assert SKIPPED_RULE.split(" {first}")[0] in user and f'<data label="{PREV_TRACK}">' in user


def test_next_song_clears_a_skip_the_engine_could_not_tell(tmp_path):
    """곡 뒤 멘트를 이미 만들어 둔 뒤에 넘겼다 — 다음 곡 뒤에 넘겼다고 말하면 안 된다."""
    scheduler, _, _ = _scheduler(tmp_path)
    _playing(scheduler)
    scheduler.on_track_skip(TRACK["track_ref"])
    _intro(scheduler, track_ref="yt:next")
    assert scheduler._skipped is None


def test_engine_logs_the_skip_and_ignores_a_song_it_does_not_know(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, segments=True, corners=["topic_talk"])
    _playing(engine.scheduler)
    events = []
    engine.telemetry._event = lambda kind, summary, **data: events.append((kind, summary))
    engine.on_track_skip({"track_ref": "yt:unknown"})
    engine.on_track_skip({"track_ref": TRACK["track_ref"]})
    engine.on_track_skip({})
    skips = [summary for kind, summary in events if summary.startswith("곡 넘기기")]
    assert [summary.split(" · ")[1] for summary in skips] == [
        "지금 나가는 곡이 아님 (yt:unknown)", TRACK["track_ref"], "지금 나가는 곡이 아님 (None)"]
    engine.telemetry.close()


def test_manager_hands_track_skip_to_the_engine():
    calls = []
    engine = type("E", (), {"on_track_skip": lambda self, payload: calls.append(payload)})()
    asyncio.run(EngineManager._route_station_event(object.__new__(EngineManager), engine,
                                                   {"type": "track.skip", "payload": {"track_ref": "yt:a"}}))
    assert calls == [{"track_ref": "yt:a"}]


def test_scenario_can_press_skip():
    control = ControlSpec(at="1:00", type="song_skip", id="s1")
    assert control.tell_engine and control.at == 60
    assert ExpectSpec(type="song_skipped", control="s1", value=3).value == 3
