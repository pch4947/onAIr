"""방송을 곡 구간과 이야기 구간으로 나눈다 (2026-12-01 결정, #407, CORNER_DESIGN 7.7.3절).

곡이 끝나면 곡 마무리가 그 곡 얘기와 그 곡 동안 온 채팅만 다루고, 주제 이야기는 그 뒤에 따로 잇는다.
채팅은 온 구간에서만 받는다. 곡 앞 질문은 곡에 대한 질문과 주제 질문을 번갈아 쓴다.
"""
import asyncio
import time

from onair_engine.corners.run import PlannedStep
from onair_engine.corners.steps import (
    ASK_RULE,
    ASK_SONG,
    ASK_SONG_RULE,
    ASK_TOPIC,
    ASKED_ALONE_RULE,
    MOOD_AFTER_ANNOUNCE_RULE,
    PREV_TRACK,
    SONG_BACK,
    SONG_BACK_ANNOUNCE_RULE,
    SONG_BACK_CHAT_RULE,
    SONG_BACK_MARKER,
    SONG_TALK_RULE,
    build_prompt,
)
from onair_engine.domain import (
    ABOUT_SELF,
    ABOUT_SONG,
    ABOUT_TALK,
    Material,
    RequestState,
    SegmentKind,
    SegmentSubmission,
)
from onair_engine.format.loader import load_format
from onair_engine.pipeline.llm import detect_step
from onair_engine.prompt_data import ASKED, TOPIC
from onair_engine.scheduler.scheduler import Asked
from test_late_reactions import _chat, _opener, _pool
from test_listener_talk import QUESTION, TRACK
from test_quiet_flow import RecordingLlm
from test_scheduler import PROFILE, _engine

IMPRESSION = "이 노래 가사가 겨울밤 골목 같아서 너무 좋아요"  # 곡 감상 — 글에 내용이 있다
SHORT = "노래 좋다 ㅋㅋ"
STORY = "퇴근길에 붕어빵 세 마리 사서 집 가는 길에 다 먹었어요"
ANSWER = "전 꼬리부터요"
SONG_QUESTION = "이 곡을 들으면 어떤 장면이 떠오르세요?"


def _scheduler(tmp_path, **config):
    engine, transport = _engine(tmp_path, dummy_tracks=False, segments=True, corners=["topic_talk"], **config)
    scheduler = engine.scheduler
    scheduler._corner_before = "topic_talk"  # 이야기 코너 바로 뒤의 곡이다
    scheduler._contract_version = 2
    states: list[tuple[str, RequestState]] = []
    scheduler.telemetry.log_request_state = lambda rid, state: states.append((rid, state))
    return scheduler, states, transport


def _intro(scheduler, **track):
    spec = scheduler.fmt.corner("music_intro")
    return asyncio.run(scheduler._build_job(PlannedStep(spec, spec.steps[0], [dict(TRACK, **track)], None)))


def _next(scheduler):
    """편성 관리자가 고른 다음 단계와 그 작업."""
    planned = scheduler._next_planned(scheduler._snapshot())
    return planned, asyncio.run(scheduler._build_job(planned))


def _expired(states) -> set[str]:
    return {rid for rid, state in states if state == RequestState.EXPIRED}


def _song_chats(scheduler, anchor_id: str, *chats: tuple[str, str, str]) -> None:
    """곡이 나가는 동안 온 채팅 — (이름, 글, 무엇에 대한 글)."""
    for rid, body, about in chats:
        chat = _chat(body, rid, about=about, anchor_id=anchor_id)
        if body == SHORT:
            chat.rule = "short_reaction"
        scheduler.pool.add(chat)


# ── 형식과 후보 풀 ────────────────────────────────────────────────────

def test_talk_and_music_formats_carry_the_wrap_up_corner():
    for name in ("talk", "music"):
        fmt = load_format(name)
        assert [s.kind for s in fmt.corner(SONG_BACK).steps] == [SONG_BACK] and SONG_BACK not in fmt.cycle
    assert SONG_BACK not in load_format("news").corners


def test_segments_can_be_turned_off(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    assert scheduler.segments
    scheduler.chat_rules = scheduler.chat_rules.model_copy(update={"song_segments": False})
    assert not scheduler.segments
    _intro(scheduler)
    assert scheduler._wrap_owed is None and scheduler._wrap_corner() is None


def test_pool_takes_song_impressions_one_by_one_only_for_the_wrap_up():
    pool = _pool()
    impression = _chat(IMPRESSION, "song", about=ABOUT_SONG, at=100.0)
    short = _chat(SHORT, "short", about=ABOUT_SONG, at=101.0, rule="short_reaction")
    story = _chat(STORY, "story", about=ABOUT_SELF, at=102.0)
    for chat in (impression, short, story):
        pool.add(chat)
    assert pool.quotable() == [story], "평소에는 곡 감상을 분위기로만 전한다"
    assert pool.quotable(song=True) == [impression, story], "내용 없는 짧은 감탄은 곡 마무리에서도 분위기로 전한다"
    assert pool.reactions(only_song=True) == [impression, short]
    assert pool.answerable(50.0) == [story] and pool.answerable(50.0, song=True) == [impression, short, story]


# ── 곡 구간 ───────────────────────────────────────────────────────────

def test_song_intro_takes_no_chat_and_starts_the_song_segment(tmp_path):
    scheduler, states, _ = _scheduler(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]  # 묻지 않는다
    scheduler.pool.add(_chat(STORY, "talk_time", about=ABOUT_SELF, at=time.time() - 30))
    before = time.time()
    job = _intro(scheduler)
    assert job.material.quotes == [], "이야기 동안 온 채팅은 그 이야기에서만 받는다"
    assert _expired(states) == {"talk_time"} and scheduler._segment_since >= before
    assert scheduler._wrap_owed == (job.material.track, job.anchor), "이 곡이 끝나면 곡 마무리가 온다"
    _intro(scheduler, dummy=True)
    assert scheduler._wrap_owed[1] is job.anchor, "더미 곡은 실제로 나가지 않는다 — 마무리하지 않는다"


def test_wrap_up_comes_first_and_reads_what_came_during_the_song(tmp_path):
    scheduler, states, _ = _scheduler(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]
    intro = _intro(scheduler)
    _song_chats(scheduler, intro.anchor.id, ("song", IMPRESSION, ABOUT_SONG), ("story", STORY, ABOUT_SELF),
                ("short", SHORT, ABOUT_SONG), ("agree", "완전 공감이에요 ㅠㅠ", ABOUT_TALK))
    planned, job = _next(scheduler)
    assert planned.corner.corner_type == SONG_BACK and job.step == SONG_BACK, "다음 차례가 무엇이든 곡 마무리가 먼저다"
    assert job.anchor is intro.anchor and job.material.extra["after_song"] == intro.material.track
    assert [q.request_id for q in job.material.quotes] == ["song"], "곡 감상도 한 건씩 받는다 — 먼저 온 글부터"
    assert {r.request_id for r in job.material.mood} == {"short", "agree"}
    assert len(scheduler.pool) == 0 and _expired(states) == {"story"}, "이 곡 동안 온 글은 이 멘트가 받거나 받지 않는다"
    assert scheduler._song_since_talk is False and scheduler._corner_before == "topic_talk"
    user = build_prompt(job.step, job.material, PROFILE).user
    for part in (SONG_BACK_MARKER, SONG_BACK_ANNOUNCE_RULE, SONG_BACK_CHAT_RULE, SONG_TALK_RULE,
                 MOOD_AFTER_ANNOUNCE_RULE, f'<data label="{PREV_TRACK}">', TRACK["title"], IMPRESSION):
        assert part in user, part
    assert f'<data label="{TOPIC}">' not in user, "곡 마무리에는 주제를 넣지 않는다"


def test_talk_after_the_wrap_up_does_not_follow_the_song(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]
    intro = _intro(scheduler)
    _song_chats(scheduler, intro.anchor.id, ("song", IMPRESSION, ABOUT_SONG))
    _next(scheduler)
    scheduler._last_quote_at = float("-inf")
    scheduler.pool.add(_chat("저는 호빵은 야채만 먹어요", "talk_time", about=ABOUT_SELF))
    opener = _opener(scheduler, after_song=scheduler._song_since_talk)
    assert "after_song" not in opener.material.extra and opener.material.mood == []
    assert [q.request_id for q in opener.material.quotes] == ["talk_time"], "이야기 동안 온 채팅은 이야기가 받는다"
    user = build_prompt(opener.step, opener.material, PROFILE).user
    assert f'<data label="{PREV_TRACK}">' not in user, "곡은 곡 마무리가 이미 알렸다"


def test_wrap_up_of_a_song_that_did_not_air_is_dropped(tmp_path):
    """조용한 방송은 곡 소개와 함께 곡 마무리까지 미리 만든다 — 소개가 거부되면 나가지 않은 곡을 마무리하게 된다."""
    scheduler, _, transport = _scheduler(tmp_path)
    scheduler.intensity = scheduler.fmt.intensity["low"]
    intro = _intro(scheduler)
    _, wrap = _next(scheduler)
    assert not scheduler._orphan_wrap(wrap) and not scheduler._orphan_wrap(intro)
    scheduler._forget_song(intro)
    assert scheduler._orphan_wrap(wrap)
    sub = SegmentSubmission(id="seg_w", station_id="st_test", audio_ref="a.wav", duration_ms=5000,
                            corner_type=SONG_BACK, kind=SegmentKind.SPEECH, priority=50, reorderable=False)
    asyncio.run(scheduler._complete(scheduler._reserve(), sub, 0, wrap.anchor, wrap))
    assert transport.segments == []
    refused = _intro(scheduler, track_ref="yt:def")
    scheduler._forget_song(refused)
    assert scheduler._wrap_corner() is None, "소개가 나가지 못한 곡은 마무리 차례를 잡지 않는다"


def test_wrap_up_does_not_change_the_corner_on_screen(tmp_path):
    scheduler, _, transport = _scheduler(tmp_path)
    scheduler._emit_corner_changed = True

    def sub(corner: str) -> SegmentSubmission:
        return SegmentSubmission(id=f"seg_{corner}", station_id="st_test", audio_ref="a.wav", duration_ms=5000,
                                 corner_type=corner, kind=SegmentKind.SPEECH, priority=50, reorderable=False)

    asyncio.run(scheduler._announce_corner(sub(SONG_BACK)))
    assert transport.station_events == []
    asyncio.run(scheduler._announce_corner(sub("topic_talk")))
    assert [event for event, _ in transport.station_events] == ["corner.changed"]


# ── 곡 앞 질문 ────────────────────────────────────────────────────────

def test_question_kinds_alternate_between_the_song_and_the_topic(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    kinds = []
    for _ in range(4):
        kinds.append(scheduler._ask_kind())
        scheduler._questions.append(QUESTION)
    assert kinds == [ASK_SONG, ASK_TOPIC, ASK_SONG, ASK_TOPIC]
    scheduler._corner_before = "music_intro"
    scheduler._questions = [QUESTION]
    assert scheduler._ask_kind() == ASK_SONG, "주제 질문은 이야기 코너 바로 뒤에서만 던진다"
    scheduler.chat_rules = scheduler.chat_rules.model_copy(update={"song_segments": False})
    assert scheduler._ask_kind() is None
    scheduler._corner_before = "topic_talk"
    assert scheduler._ask_kind() == ASK_TOPIC, "구간으로 나누지 않으면 예전처럼 주제만 묻는다"


def test_song_question_is_asked_about_the_song_and_answered_in_the_wrap_up(tmp_path):
    scheduler, _, _ = _scheduler(tmp_path)
    intro = _intro(scheduler)
    assert intro.material.extra["ask"] and intro.material.extra["ask_kind"] == ASK_SONG
    user = build_prompt(intro.step, intro.material, PROFILE).user
    assert ASK_SONG_RULE in user and ASK_RULE not in user and f'<data label="{TOPIC}">' not in user
    scheduler._ask_pending = False
    scheduler._asked = Asked("seg_i", SONG_QUESTION, time.time() - 1, intro.anchor.id, "topic_talk", ASK_SONG)
    assert scheduler._answer_corner() is None, "곡에 대한 질문은 곡 마무리가 받는다 — 이야기 코너를 당기지 않는다"
    _song_chats(scheduler, intro.anchor.id, ("song", "눈 오는 골목이 떠올라요", ABOUT_SONG), ("story", STORY, ABOUT_SELF))
    _, wrap = _next(scheduler)
    assert wrap.material.extra["asked"] == SONG_QUESTION and wrap.material.extra["optional_quotes"]
    assert {q.request_id for q in wrap.material.quotes} == {"song", "story"}, "곡 감상이 곧 답이다"
    assert wrap.material.mood == [] and scheduler._asked is None and scheduler._wrap_at is None
    user = build_prompt(wrap.step, wrap.material, PROFILE).user
    assert f'<data label="{ASKED}">\n{SONG_QUESTION}\n</data>' in user and SONG_TALK_RULE in user
    assert SONG_BACK_ANNOUNCE_RULE not in user, "질문으로 돌아오는 멘트는 답부터 받는다"


def test_topic_question_is_left_for_the_talk_after_the_wrap_up(tmp_path):
    scheduler, states, _ = _scheduler(tmp_path)
    scheduler._questions.append(SONG_QUESTION)  # 이번은 주제 질문 차례다
    intro = _intro(scheduler)
    assert intro.material.extra["ask_kind"] == ASK_TOPIC
    assert ASK_RULE in build_prompt(intro.step, intro.material, PROFILE).user
    scheduler._ask_pending = False
    started = scheduler._segment_since
    scheduler._asked = Asked("seg_i", QUESTION, time.time() - 1, intro.anchor.id, "topic_talk", ASK_TOPIC)
    _song_chats(scheduler, intro.anchor.id, ("song", IMPRESSION, ABOUT_SONG), ("answer", ANSWER, ABOUT_TALK))
    _, wrap = _next(scheduler)
    assert "asked" not in wrap.material.extra and [q.request_id for q in wrap.material.quotes] == ["song"]
    assert [r.request_id for r in scheduler.pool.items] == ["answer"], "답 후보는 주제 이야기가 받게 둔다"
    assert scheduler._segment_since == started and scheduler._wrap_at is not None
    wrap_at = scheduler._wrap_at
    scheduler.pool.add(_chat("내일 출근하기 싫어요", "late", about=ABOUT_SELF))
    opener = _opener(scheduler, after_song=scheduler._song_since_talk)
    assert opener.material.extra["asked"] == QUESTION
    assert "answer" in {q.request_id for q in opener.material.quotes}
    assert scheduler._segment_since == wrap_at and scheduler._wrap_at is None, "답을 받은 뒤에 구간을 가른다"
    assert "answer" not in _expired(states)


def test_song_question_without_a_wrap_up_is_dropped(tmp_path):
    """운영자가 흐름을 바꿔 곡 마무리가 오지 않으면 곡에 대한 질문을 접는다 — 두면 다시 묻지 못한다."""
    scheduler, _, _ = _scheduler(tmp_path)
    scheduler._asked = Asked("seg_i", SONG_QUESTION, time.time(), None, "topic_talk", ASK_SONG)
    assert scheduler._should_ask(Material(topic="겨울 간식", track=dict(TRACK)), time.time())
    assert scheduler._asked is None


# ── 방송 전체 ─────────────────────────────────────────────────────────

def test_broadcast_goes_intro_then_wrap_up_then_talk(tmp_path):
    engine, _ = _engine(tmp_path, dummy_tracks=False, segments=True, corners=["topic_talk"], topic="겨울 간식")
    scheduler = engine.scheduler
    scheduler.pipeline.llm = llm = RecordingLlm()
    engine.topic_plan._llm.delay_sec = 0
    engine.on_track_queued({"track": dict(TRACK), "source": "playlist"})
    asyncio.run(engine.run(max_segments=14))
    engine.telemetry.close()
    prompts = [p.user for p in llm.generated]
    steps = [detect_step(user) for user in prompts]
    intro = steps.index("music_intro")
    assert ASK_SONG_RULE in prompts[intro], "첫 질문은 그 곡에 대한 것이다"
    assert steps[intro + 1] == SONG_BACK and ASKED_ALONE_RULE in prompts[intro + 1]
    assert steps[intro + 2] in ("talk_open", "talk_resume")
    assert f'<data label="{PREV_TRACK}">' not in prompts[intro + 2] and f'<data label="{ASKED}">' not in prompts[intro + 2]
    assert steps.count(SONG_BACK) == 1
