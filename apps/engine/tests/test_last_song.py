"""마지막 곡 — 엔딩의 끝인사는 곡을 기다린다. 기다리는 동안 멘트로 잇고, 끝내 없으면 곡 없이 닫는다.

곡이 아직 없을 때 끝인사 단계를 건너뛰면 엔딩이 끝나고 엔진이 멈춘다 — 백엔드가 곡을 찾아 받는 사이(수십 초)
방송이 마지막 곡 없이 끝났다 (2026-12-09 방송 두 번).
"""
import asyncio
import dataclasses
import time
from types import SimpleNamespace

from onair_engine.corners.run import AWAIT_TRACK, CornerRun, Thread
from onair_engine.corners.steps import build_prompt
from onair_engine.domain import Material
from onair_engine.format.clock import ClockEntry
from onair_engine.pipeline.llm import detect_step
from onair_engine.scheduler import scheduler as sched
from test_scheduler import FakePipeline, _engine, _glue

TRACK = {"track_ref": "yt:last", "title": "밤편지", "artist": "아이유", "duration_ms": 200_000}


def _closing_run(engine) -> CornerRun:
    s = engine.scheduler
    run = CornerRun(ClockEntry(s.fmt.corner(s.fmt.closing)), sources=s.sources, intensity=s.intensity,
                    thread=Thread())
    s._run = run
    return run


def _ctx(buffer_sec: float, inflight: int = 0):
    return SimpleNamespace(generated_buffer_sec=buffer_sec, inflight_generations=inflight)


def test_farewell_waits_for_track_then_takes_it(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, format="music")
    run = _closing_run(engine)
    assert run.next_step().step.kind == "closing_lookback"
    assert run.next_step() is AWAIT_TRACK, "곡이 없다고 끝인사를 건너뛰지 않는다"
    assert run.next_step() is AWAIT_TRACK
    engine.on_track_queued({"track": TRACK, "source": "dj_pick"})
    planned = run.next_step()
    assert planned.step.kind == "closing_farewell" and planned.items[0]["track_ref"] == "yt:last"
    assert run.next_step() is None


def test_farewell_goes_without_track_after_waiting(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, format="music")
    run = _closing_run(engine)
    run.next_step()
    assert run.next_step() is AWAIT_TRACK
    run.track_wait_since = time.time() - 61  # wait_sec(60)을 넘겼다
    planned = run.next_step()
    assert planned.step.kind == "closing_farewell" and planned.items == []
    assert run.next_step() is None


def test_waiting_talks_only_when_buffer_runs_low(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, format="music")
    asyncio.run(engine.glue.prerender())
    s = engine.scheduler
    s._end_at = time.time() + 300
    run = _closing_run(engine)
    assert s._while_waiting_for_track(_ctx(25)) is sched._TRACK_WAIT, "남은 멘트가 넉넉하면 기다리기만 한다"
    assert s._while_waiting_for_track(_ctx(8, inflight=1)) is sched._TRACK_WAIT, "만드는 멘트가 잇는다"
    assert s._while_waiting_for_track(_ctx(2, inflight=1)) is sched._TRACK_WAIT, \
        "앞 멘트를 만드는 중이면 대기 문구를 넣지 않는다"
    talk = s._while_waiting_for_track(_ctx(8))
    assert talk.step.kind == "closing_wait"
    hold = s._while_waiting_for_track(_ctx(2, inflight=1))
    assert hold.step.kind == "glue" and hold.step.glue == "hold", "잇는 멘트가 늦으면 대기 문구가 받친다"
    assert s._while_waiting_for_track(_ctx(1, inflight=1)) is sched._TRACK_WAIT, "대기 문구는 한 번만"
    kinds = [s._while_waiting_for_track(_ctx(0)) for _ in range(5)]
    assert sum(1 for k in kinds if k is not sched._TRACK_WAIT) == sched._MAX_WAIT_TALKS - 1
    assert run.wait_talks == sched._MAX_WAIT_TALKS


def test_stops_waiting_near_broadcast_end(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, format="music")
    s = engine.scheduler
    s._end_at = time.time() + sched._FAREWELL_LEAD_SEC - 1
    run = _closing_run(engine)
    assert s._while_waiting_for_track(_ctx(0)) is None
    assert run.stop_waiting
    run.next_step()  # 돌아보기
    assert run.next_step().items == [], "끝인사를 만들 시간은 남긴다 — 곡 없이 낸다"


def test_goodbye_prompt_has_no_song_and_its_own_step():
    prompt = build_prompt("closing_goodbye", Material(), _profile())
    assert detect_step(prompt.user) == "closing_goodbye"
    assert "곡을 소개하거나" in prompt.user and "마지막 곡을 소개" not in prompt.user
    wait = build_prompt("closing_wait", Material(topic="겨울 간식"), _profile())
    assert detect_step(wait.user) == "closing_wait"


def _profile():
    from test_scheduler import PROFILE
    return PROFILE


class LateTrack(FakePipeline):
    """세그먼트마다 id를 따로 준다 — 같은 단계가 여러 번 나간다."""

    async def run(self, job):
        sub = await super().run(job)
        return dataclasses.replace(sub, id=f"{job.step}:{self.calls}")


def test_broadcast_talks_while_waiting_then_plays_late_track(tmp_path):
    engine, transport = _engine(tmp_path, dummy_tracks=False, format="music", broadcast_minutes=1)
    engine.scheduler.pipeline = LateTrack()

    async def scenario():
        task = asyncio.create_task(engine.run())
        for _ in range(500):  # 엔딩이 곡을 기다리며 한 멘트 이을 때까지
            run = engine.scheduler._run
            if run is not None and run.wait_talks:
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("엔딩이 곡을 기다리지 않았다")
        engine.on_track_queued({"track": TRACK, "source": "dj_pick"})
        await asyncio.wait_for(task, 30)

    asyncio.run(scenario())
    steps = [s.id.split(":")[0] for s in transport.segments if not _glue(s)]
    assert "closing_wait" in steps
    last = transport.segments[-1]
    assert last.id.startswith("closing_farewell") and last.music_ref == "yt:last", "마지막 곡이 나간다"


def test_broadcast_closes_without_track_when_none_arrives(tmp_path):
    engine, transport = _engine(tmp_path, dummy_tracks=False, format="music", broadcast_minutes=1)
    engine.scheduler.pipeline = LateTrack()

    async def scenario():
        task = asyncio.create_task(engine.run())
        for _ in range(500):
            run = engine.scheduler._run
            if run is not None and run.track_wait_since is not None:
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("엔딩이 곡을 기다리지 않았다")
        run.track_wait_since -= 61  # 기다릴 만큼 기다렸다
        await asyncio.wait_for(task, 30)

    asyncio.run(scenario())
    last = transport.segments[-1]
    assert last.id.startswith("closing_goodbye") and last.music_ref is None


def test_closing_asks_for_a_song_without_waiting_for_track_start(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, format="music")
    engine.tracks.taken_at = time.time()  # 앞 곡을 소개했고 아직 시작 통보가 없다
    engine._pick_after = 0.0
    assert not engine._needs_pick(time.time()), "방송 중에는 곡 시작 통보를 기다린다"
    _closing_run(engine)
    assert engine._needs_pick(time.time()), "엔딩에서는 바로 곡을 고른다"
